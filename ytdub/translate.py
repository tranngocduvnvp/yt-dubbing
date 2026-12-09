"""Dịch bằng LLM qua API tương thích OpenAI (mặc định Qwen3.8-Flash trên Alibaba Model Studio).

Hai bước, đều chạy song song theo lô, kết quả cache theo hash prompt để chạy lại không tốn tiền:
1. `sentence_ends`: LLM chỉ đánh dấu chỗ HẾT CÂU trên chuỗi mẩu phụ đề (phụ đề tự động không có dấu câu). Rẻ: đầu ra
   chỉ là danh sách id. Lô có phần chồng hai đầu để câu nằm vắt qua ranh giới lô vẫn được thấy trọn.
2. `translate_chunks`: mỗi câu trọn vẹn (nhóm mẩu từ bước 1) dịch thành một câu tiếng Việt, ngân sách âm tiết tính
   cho cả câu. Trước đây gom + dịch cùng lúc với ngân sách từng mẩu → LLM dịch vụn theo mảnh, có khi đẩy nửa câu
   sang nhóm sau → TTS đọc đứt đoạn, lệch nhịp.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path

from openai import AsyncOpenAI, BadRequestError

from .models import Chunk, Segment
from .segment import SENT_END, make_batches
from .usage import UsageLog

SYSTEM_SENTENCES = """Bạn chia câu cho phụ đề video tiếng Anh.
Đầu vào là JSON gồm các mẩu phụ đề liên tiếp ("chunks"), mỗi mẩu có id, en (chữ, thường từ nhận dạng giọng nói tự
động nên thiếu dấu câu) và t (giây bắt đầu).

Hãy xác định mẩu KẾT THÚC của từng câu:
- Một câu = một ý trọn vẹn, đọc lên tự nhiên. Không kết thúc câu giữa cụm từ, giữa "the ... of", trước tân ngữ, trước
  bổ ngữ còn dang dở.
- Câu dài hơn ~15 giây thì tách ở ranh giới mệnh đề (and, but, so, which, because…), mỗi phần vẫn phải trọn nghĩa.
- Lời chào, câu cảm thán ngắn là câu riêng.

Chỉ trả về JSON dạng: {"ends": [3, 7, 12]} (id mẩu cuối của mỗi câu, tăng dần)."""

SYSTEM_TRANSLATE = """Bạn là biên dịch viên thuyết minh video từ tiếng Anh sang tiếng Việt.
Đầu vào là JSON gồm các câu tiếng Anh liên tiếp ("items"), mỗi câu có:
- id
- en: MỘT câu hoàn chỉnh, thường từ nhận dạng giọng nói tự động nên có thể nghe sai
- syl_min, syl_max: khoảng số âm tiết tiếng Việt để đọc vừa khít thời lượng của câu gốc

Nhiệm vụ:
1. Dịch TỪNG câu thành một câu tiếng Việt văn nói, trọn vẹn, tự nhiên, kiểu thuyết minh truyền hình, có dấu câu cuối.
2. Bản dịch của mục nào chỉ chứa nội dung của đúng mục đó: KHÔNG đẩy phần còn lại sang mục sau, KHÔNG kéo ý của mục
   trước / sau vào.
3. Số âm tiết bản dịch (đếm theo dấu cách) PHẢI nằm trong [syl_min, syl_max] — dịch quá ngắn thì giọng nói xong sớm
   rồi im lặng, lệch hình. Ngắn hơn syl_min thì dịch đầy đủ, tự nhiên hơn (giữ trọn ý, thêm từ nối kiểu văn nói, diễn
   giải rõ) — không thêm ý mới. Dài hơn syl_max thì lược từ đệm, ý phụ.
4. Sửa lỗi nghe sai theo ngữ cảnh (vd "pfka" → Kafka). Giữ nguyên tên riêng, thương hiệu, thuật ngữ kỹ thuật quen dùng.
5. Phần "context" (nếu có) là các câu ngay trước, chỉ để hiểu mạch, không dịch.

Chỉ trả về JSON dạng: {"items": [{"id": 0, "vi": "..."}, {"id": 1, "vi": "..."}]}"""

SYSTEM_PLAIN = """Dịch từng đoạn phụ đề tiếng Anh sau sang tiếng Việt văn nói, kiểu thuyết minh.
Mỗi mục có id, en, syl_min, syl_max (khoảng số âm tiết, đếm theo dấu cách). Giữ trong khoảng đó; sửa lỗi nghe sai
theo ngữ cảnh.
Chỉ trả về JSON dạng: {"items": [{"id": 0, "vi": "..."}]}"""

SYSTEM_SHORTEN = """Các câu thuyết minh tiếng Việt sau đọc không kịp thời lượng của cảnh.
Mỗi mục có id, en (câu gốc), vi (bản dịch hiện tại, quá dài), syl (số âm tiết tối đa, đếm theo dấu cách).
Viết lại vi ngắn gọn hơn: giữ ý chính, bỏ ý phụ và từ đệm, KHÔNG vượt syl âm tiết, vẫn tự nhiên.
Chỉ trả về JSON dạng: {"items": [{"id": 0, "vi": "..."}]}"""

LANG_NAMES = {"en": "tiếng Anh", "zh": "tiếng Trung", "ja": "tiếng Nhật", "ko": "tiếng Hàn", "fr": "tiếng Pháp",
              "de": "tiếng Đức", "es": "tiếng Tây Ban Nha", "ru": "tiếng Nga", "th": "tiếng Thái",
              "yue": "tiếng Quảng Đông"}
NO_SPACE = {"zh", "ja", "yue", "th"}
_EXTRA = {
    "zh": "\nTên người, địa danh Trung Quốc: viết âm Hán Việt (北京 → Bắc Kinh, 李明 → Lý Minh). Chữ gốc do máy nghe "
          "nên có thể sai chữ đồng âm (老固 → 牢固): sửa theo ngữ cảnh trước khi dịch.",
    "ja": "\nTên riêng tiếng Nhật: phiên âm Latin (東京 → Tokyo). Chữ gốc do máy nghe nên có thể sai: sửa theo ngữ cảnh.",
}


def for_lang(system: str, lang: str) -> str:
    """Prompt cho ngôn ngữ gốc `lang`. Tiếng Anh giữ nguyên prompt (cache cũ vẫn dùng được)."""
    if lang == "en":
        return system
    name = LANG_NAMES.get(lang, f"ngôn ngữ gốc (mã {lang})")
    out = system.replace("tiếng Anh", name)
    if lang in NO_SPACE:
        out = out.replace("thiếu dấu câu", "thiếu hoặc sai dấu câu, có khi cắt giữa một từ")
    return out + _EXTRA.get(lang, "")


def join_text(parts: list[str], lang: str = "en") -> str:
    return ("" if lang in NO_SPACE else " ").join(parts)


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def syllables(text: str) -> int:
    return len(text.split())


MAX_SENTENCE_S = 25.0  # câu dài hơn → tự tách ở khoảng ngừng dài nhất (LLM quên tách)


def split_sentences(chunks: list[Chunk], ends: set[int], max_s: float = MAX_SENTENCE_S) -> list[list[Chunk]]:
    """Nhóm chunk thành câu theo `ends` (id chunk cuối câu); chunk cuối cùng luôn kết thúc câu."""
    out: list[list[Chunk]] = []
    cur: list[Chunk] = []
    for i, c in enumerate(chunks):
        cur.append(c)
        if c.id in ends or i == len(chunks) - 1:
            out.extend(_cap_length(cur, max_s))
            cur = []
    return out


def _cap_length(group: list[Chunk], max_s: float = MAX_SENTENCE_S) -> list[list[Chunk]]:
    if len(group) < 2 or group[-1].end - group[0].start <= max_s:
        return [group]
    k = max(range(1, len(group)), key=lambda k: group[k].start - group[k - 1].end)
    return _cap_length(group[:k], max_s) + _cap_length(group[k:], max_s)


def fallback_ends(chunks: list[Chunk]) -> set[int]:
    """Không hỏi được LLM: hết câu ở dấu câu hoặc chỗ ngừng ≥ 1 s."""
    return {
        c.id
        for i, c in enumerate(chunks)
        if SENT_END.search(c.text) or (i + 1 < len(chunks) and chunks[i + 1].start - c.end >= 1.0)
    }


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
        self.dropped: set[str] = set()  # tham số nhà cung cấp không nhận (tự phát hiện, xem _create)

    async def _create(self, messages: list[dict], **extra):
        """chat.completions.create; nhà cung cấp báo 400 vì một tham số (response_format, temperature, extra_body —
        vd model GPT suy luận chỉ nhận temperature mặc định, Groq / Gemini không nhận enable_thinking) → bỏ tham số
        đó, nhớ cho các lượt sau, gọi lại."""
        while True:
            kw: dict = {"model": self.model, "messages": messages, **extra}
            if "response_format" not in self.dropped:
                kw["response_format"] = {"type": "json_object"}
            if "temperature" not in self.dropped:
                kw["temperature"] = self.temperature
            if self.extra_body and "extra_body" not in self.dropped:
                kw["extra_body"] = self.extra_body
            try:
                return await self.client.chat.completions.create(**kw)
            except BadRequestError as e:
                drop = _param_to_drop(str(e), kw, self.dropped)
                if drop is None:
                    raise
                self.dropped.add(drop)

    async def _json(self, system: str, payload: dict, sem: asyncio.Semaphore | None = None) -> dict:
        user = json.dumps(payload, ensure_ascii=False)
        key = hashlib.sha1(f"{self.model}\n{system}\n{user}".encode()).hexdigest()
        cpath = self.cache_dir / f"{key}.json" if self.cache_dir else None
        if cpath and cpath.exists():
            self.usage["cache_hits"] += 1
            if self.usage_log:
                self.usage_log.cache_hit()
            return json.loads(cpath.read_text("utf-8"))
        async with sem or self.sem:
            for attempt in range(3):
                resp = await self._create(
                    [{"role": "system", "content": system}, {"role": "user", "content": user}])
                self.usage["calls"] += 1
                if resp.usage:
                    self.usage["prompt_tokens"] += resp.usage.prompt_tokens or 0
                    self.usage["completion_tokens"] += resp.usage.completion_tokens or 0
                    if self.usage_log:
                        self.usage_log.record(resp.usage.prompt_tokens or 0, resp.usage.completion_tokens or 0)
                try:
                    data = parse_json(resp.choices[0].message.content or "")
                    break
                except json.JSONDecodeError:
                    if attempt == 2:
                        raise
        if cpath:
            cpath.parent.mkdir(parents=True, exist_ok=True)
            cpath.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        return data

    async def sentence_ends(self, chunks: list[Chunk], title: str = "", overlap: int = 8, lang: str = "en") -> set[int]:
        """Id chunk kết thúc câu. Lô ~60 chunk chạy song song, mỗi lô thấy thêm `overlap` chunk hai đầu; ranh giới
        trong phần chính của lô nào thì lấy theo lô đó."""
        if not chunks:
            return set()
        batches = make_batches(chunks, target=60, slack=10)
        pos = {c.id: i for i, c in enumerate(chunks)}
        # lô chia câu nhẹ (đầu ra chỉ vài chục số) → gửi nhiều lô cùng lúc hơn bước dịch: video 1 giờ ~27 lô
        wide = asyncio.Semaphore(16)

        async def one(b: list[Chunk]) -> set[int]:
            lo, hi = pos[b[0].id], pos[b[-1].id] + 1
            seen = chunks[max(0, lo - overlap) : hi + overlap]
            payload = {
                "video_title": title,
                "chunks": [{"id": c.id, "en": c.text, "t": round(c.start, 1)} for c in seen],
            }
            try:
                data = await self._json(for_lang(SYSTEM_SENTENCES, lang), payload, wide)
                got = {int(x) for x in data.get("ends") or [] if str(x).lstrip("-").isdigit()}
            except Exception:  # LLM trả rác / lỗi mạng → đoán theo dấu câu + chỗ ngừng
                got = set()
            main = {c.id for c in b}
            mine = got & main
            return mine if mine else fallback_ends(b)

        ends: set[int] = set()
        for part in await asyncio.gather(*(one(b) for b in batches)):
            ends |= part
        ends.add(chunks[-1].id)
        return ends

    async def translate_chunks(
        self,
        chunks: list[Chunk],
        sps: float,
        title: str = "",
        ends: set[int] | None = None,
        context: list[str] | None = None,
        lang: str = "en",
    ) -> list[Segment]:
        """Chunk → câu (theo `ends`, không có thì hỏi LLM) → dịch từng câu. Lô ~30 câu chạy song song."""
        if not chunks:
            return []
        if ends is None:
            ends = await self.sentence_ends(chunks, title, lang=lang)
        # chữ do Whisper nghe: câu viết liền dễ bị gộp rất dài → giới hạn ngắn hơn cho phụ đề gọn
        sents = split_sentences(chunks, ends, MAX_SENTENCE_S if lang == "en" else 14.0)
        batches = [sents[i : i + 30] for i in range(0, len(sents), 30)]
        ctxs = [(context or []) if i == 0 else [join_text([c.text for c in g], lang) for g in batches[i - 1][-2:]]
                for i in range(len(batches))]
        results = await asyncio.gather(
            *(self._translate_sentences(b, ctx, sps, title, lang) for b, ctx in zip(batches, ctxs, strict=True))
        )
        segs = [
            Segment(0, g[0].start, g[-1].end, join_text([c.text for c in g], lang), vi, [c.id for c in g])
            for b, vis in zip(batches, results, strict=True)
            for g, vi in zip(b, vis, strict=True)
        ]
        for i, s in enumerate(segs):
            s.id = i
        return segs

    async def _translate_sentences(
        self, sents: list[list[Chunk]], context: list[str], sps: float, title: str, lang: str = "en"
    ) -> list[str]:
        items = [
            {"id": k, "en": join_text([c.text for c in g], lang), "syl_min": round(b * 0.85), "syl_max": b}
            for k, g in enumerate(sents)
            for b in [max(2, round(sum(c.slot for c in g) * sps))]
        ]
        data = await self._json(for_lang(SYSTEM_TRANSLATE, lang),
                                {"video_title": title, "context": context, "items": items})
        got = _items(data)
        missing = [it for it in items if not got.get(it["id"])]
        if missing:  # LLM bỏ sót câu → dịch riêng các câu đó
            got.update(_items(await self._json(for_lang(SYSTEM_PLAIN, lang), {"items": missing})))
        return [got.get(it["id"]) or it["en"] for it in items]

    async def shorten(self, segs: list[Segment], sps: float, factor: float = 0.85, lang: str = "en") -> None:
        """Rút gọn bản dịch của các câu đọc quá dài so với slot (sửa tại chỗ)."""
        for i in range(0, len(segs), 40):
            part = segs[i : i + 40]
            data = await self._json(
                for_lang(SYSTEM_SHORTEN, lang),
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


def parse_json(text: str) -> dict:
    """JSON trong câu trả lời: nhà cung cấp không hỗ trợ response_format hay bọc ```json … ``` hoặc thêm chữ quanh."""
    t = _FENCE.sub("", text.strip())
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        a, b = t.find("{"), t.rfind("}")
        if 0 <= a < b:
            return json.loads(t[a:b + 1])
        raise


def _param_to_drop(msg: str, kw: dict, dropped: set[str]) -> str | None:
    m = msg.lower()
    for name, words in (("response_format", ("response_format", "json_object", "json mode")),
                        ("temperature", ("temperature",)),
                        ("extra_body", ("enable_thinking", "unrecognized", "unknown", "extra", "additional"))):
        if name in kw and any(w in m for w in words):
            return name
    for name in ("extra_body", "response_format", "temperature"):  # lỗi không nói rõ tham số → bỏ dần
        if name in kw and name not in dropped:
            return name
    return None


def _items(data: dict) -> dict[int, str]:
    out: dict[int, str] = {}
    for it in data.get("items") or []:
        try:
            out[int(it["id"])] = str(it.get("vi") or "").strip()
        except (KeyError, TypeError, ValueError):
            continue
    return out
