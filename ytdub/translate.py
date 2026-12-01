"""Dịch bằng LLM qua API tương thích OpenAI (mặc định Qwen3.8-Flash trên Alibaba Model Studio).

Một lần gọi cho mỗi lô ~50 chunk: LLM vừa gom chunk liên tiếp thành câu, vừa dịch, vừa giữ số âm tiết trong ngân
sách thời gian. Lô chạy song song; kết quả cache theo hash prompt để chạy lại không tốn tiền.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path

from openai import AsyncOpenAI

from .models import Chunk, Segment
from .segment import make_batches
from .usage import UsageLog

SYSTEM_GROUP = """Bạn là biên dịch viên thuyết minh video từ tiếng Anh sang tiếng Việt.
Đầu vào là JSON gồm các đoạn phụ đề ngắn ("chunks") theo thứ tự thời gian. Mỗi đoạn có:
- id
- en: chữ tiếng Anh, thường từ nhận dạng giọng nói tự động nên thiếu dấu câu và có thể nghe sai
- syl: số âm tiết tiếng Việt tối đa đọc kịp trong thời lượng của đoạn đó

Nhiệm vụ:
1. Gom các đoạn LIÊN TIẾP thành câu hoặc vế câu hoàn chỉnh, mỗi nhóm tối đa 4 đoạn (câu dài thì tách theo vế).
   Mọi id phải có mặt đúng một lần, đúng thứ tự.
2. Dịch mỗi nhóm sang tiếng Việt văn nói, tự nhiên, kiểu thuyết minh truyền hình.
3. Số âm tiết bản dịch (đếm theo dấu cách) KHÔNG vượt tổng syl của các đoạn trong nhóm.
   Thà lược ý phụ và từ đệm còn hơn để câu dài.
4. Sửa lỗi nghe sai theo ngữ cảnh (vd "pfka" → Kafka). Giữ nguyên tên riêng, thương hiệu, thuật ngữ kỹ thuật quen dùng.
5. Phần "context" (nếu có) là các câu ngay trước, chỉ để hiểu mạch, không dịch.

Chỉ trả về JSON dạng: {"groups": [{"ids": [0, 1], "vi": "..."}, {"ids": [2], "vi": "..."}]}"""

SYSTEM_PLAIN = """Dịch từng đoạn phụ đề tiếng Anh sau sang tiếng Việt văn nói, kiểu thuyết minh.
Mỗi mục có id, en, syl (số âm tiết tối đa, đếm theo dấu cách). Không vượt syl; sửa lỗi nghe sai theo ngữ cảnh.
Chỉ trả về JSON dạng: {"items": [{"id": 0, "vi": "..."}]}"""

SYSTEM_SHORTEN = """Các câu thuyết minh tiếng Việt sau đọc không kịp thời lượng của cảnh.
Mỗi mục có id, en (câu gốc), vi (bản dịch hiện tại, quá dài), syl (số âm tiết tối đa, đếm theo dấu cách).
Viết lại vi ngắn gọn hơn: giữ ý chính, bỏ ý phụ và từ đệm, KHÔNG vượt syl âm tiết, vẫn tự nhiên.
Chỉ trả về JSON dạng: {"items": [{"id": 0, "vi": "..."}]}"""

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def syllables(text: str) -> int:
    return len(text.split())


def validate_groups(data: dict, expected: list[int]) -> tuple[list[tuple[list[int], str]], list[int]]:
    """Giữ các nhóm hợp lệ (id liên tiếp, đúng thứ tự, không trùng); trả (nhóm, id bị thiếu)."""
    pos_of = {cid: i for i, cid in enumerate(expected)}
    taken = [False] * len(expected)
    groups: list[tuple[int, list[int], str]] = []
    for g in data.get("groups") or []:
        if not isinstance(g, dict):
            continue
        vi = str(g.get("vi") or "").strip()
        try:
            ids = [int(x) for x in g.get("ids") or []]
        except (TypeError, ValueError):
            continue
        if not ids or not vi:
            continue
        pos = [pos_of.get(x) for x in ids]
        if None in pos or pos != list(range(pos[0], pos[0] + len(pos))) or any(taken[p] for p in pos):
            continue
        for p in pos:
            taken[p] = True
        groups.append((pos[0], ids, vi))
    groups.sort()
    missing = [expected[p] for p, t in enumerate(taken) if not t]
    return [(ids, vi) for _, ids, vi in groups], missing


class Translator:
    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: str,
        extra_body: dict | None = None,
        cache_dir: Path | None = None,
        concurrency: int = 4,
        temperature: float = 0.3,
        usage_log: UsageLog | None = None,
    ):
        self.model = model
        self.client = AsyncOpenAI(base_url=base_url, api_key=api_key, max_retries=3, timeout=180)
        self.extra_body = extra_body or None
        self.cache_dir = cache_dir
        self.sem = asyncio.Semaphore(concurrency)
        self.temperature = temperature
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0, "cache_hits": 0}
        self.usage_log = usage_log  # sổ token theo ngày (popup extension hiện)

    async def _json(self, system: str, payload: dict) -> dict:
        user = json.dumps(payload, ensure_ascii=False)
        key = hashlib.sha1(f"{self.model}\n{system}\n{user}".encode()).hexdigest()
        cpath = self.cache_dir / f"{key}.json" if self.cache_dir else None
        if cpath and cpath.exists():
            self.usage["cache_hits"] += 1
            if self.usage_log:
                self.usage_log.cache_hit()
            return json.loads(cpath.read_text("utf-8"))
        async with self.sem:
            for attempt in range(3):
                resp = await self.client.chat.completions.create(
                    model=self.model,
                    messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                    response_format={"type": "json_object"},
                    temperature=self.temperature,
                    extra_body=self.extra_body,
                )
                self.usage["calls"] += 1
                if resp.usage:
                    self.usage["prompt_tokens"] += resp.usage.prompt_tokens or 0
                    self.usage["completion_tokens"] += resp.usage.completion_tokens or 0
                    if self.usage_log:
                        self.usage_log.record(resp.usage.prompt_tokens or 0, resp.usage.completion_tokens or 0)
                try:
                    data = json.loads(_FENCE.sub("", (resp.choices[0].message.content or "").strip()))
                    break
                except json.JSONDecodeError:
                    if attempt == 2:
                        raise
        if cpath:
            cpath.parent.mkdir(parents=True, exist_ok=True)
            cpath.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        return data

    async def translate_chunks(self, chunks: list[Chunk], sps: float, title: str = "") -> list[Segment]:
        by_id = {c.id: c for c in chunks}
        batches = make_batches(chunks)
        contexts = [[] if i == 0 else [c.text for c in batches[i - 1][-3:]] for i in range(len(batches))]
        results = await asyncio.gather(
            *(self._translate_batch(b, ctx, sps, title) for b, ctx in zip(batches, contexts, strict=True))
        )
        segs: list[Segment] = []
        for groups in results:
            for ids, vi in groups:
                cs = [by_id[i] for i in ids]
                segs.append(Segment(0, cs[0].start, cs[-1].end, " ".join(c.text for c in cs), vi, ids))
        segs.sort(key=lambda s: s.start)
        for i, s in enumerate(segs):
            s.id = i
        return segs

    async def _translate_batch(
        self, batch: list[Chunk], context: list[str], sps: float, title: str
    ) -> list[tuple[list[int], str]]:
        payload = {
            "video_title": title,
            "context": context,
            "chunks": [{"id": c.id, "en": c.text, "syl": max(2, round(c.slot * sps))} for c in batch],
        }
        data = await self._json(SYSTEM_GROUP, payload)
        groups, missing = validate_groups(data, [c.id for c in batch])
        if missing:  # LLM bỏ sót / gom sai → dịch riêng từng chunk còn thiếu
            miss = [c for c in batch if c.id in set(missing)]
            plain = await self._json(
                SYSTEM_PLAIN,
                {"items": [{"id": c.id, "en": c.text, "syl": max(2, round(c.slot * sps))} for c in miss]},
            )
            got = {int(it["id"]): str(it.get("vi") or "").strip() for it in plain.get("items") or [] if "id" in it}
            groups += [([c.id], got.get(c.id) or c.text) for c in miss]
        return groups

    async def shorten(self, segs: list[Segment], sps: float, factor: float = 0.85) -> None:
        """Rút gọn bản dịch của các câu đọc quá dài so với slot (sửa tại chỗ)."""
        for i in range(0, len(segs), 40):
            part = segs[i : i + 40]
            data = await self._json(
                SYSTEM_SHORTEN,
                {
                    "items": [
                        {"id": s.id, "en": s.en, "vi": s.vi, "syl": max(2, int(s.slot * sps * factor))} for s in part
                    ]
                },
            )
            got = {}
            for it in data.get("items") or []:
                try:
                    got[int(it["id"])] = str(it.get("vi") or "").strip()
                except (KeyError, TypeError, ValueError):
                    continue
            for s in part:
                new = got.get(s.id)
                if new and syllables(new) < syllables(s.vi):
                    s.vi, s.shortened = new, True
