"""Từ → chunk (mẩu ngắn có mốc thời gian) → lô gửi LLM.

Không tự đoán ranh giới câu ở đây: phụ đề tự động không có dấu câu. Ta chỉ cắt thành mẩu ngắn theo khoảng
ngừng, rồi để LLM gom các mẩu liên tiếp thành câu khi dịch (một lần gọi làm cả hai việc).
"""

from __future__ import annotations

import re

from .models import Chunk, Word

SENT_END = re.compile(r"[.!?…。！？][\"'”’)\]」』]*$")
_SPEAKER = {">>", "-", "–", "—"}


def chunk_words(words: list[Word], gap: float = 0.6, max_words: int = 12) -> list[Chunk]:
    chunks: list[Chunk] = []
    cur: list[Word] = []

    def flush(next_start: float | None) -> None:
        if not cur:
            return
        last = cur[-1].start
        end = last + (min(next_start - last, 0.5) if next_start is not None else 0.5)
        chunks.append(Chunk(len(chunks), cur[0].start, end, " ".join(w.text for w in cur)))
        cur.clear()

    for i, w in enumerate(words):
        nxt = words[i + 1].start if i + 1 < len(words) else None
        if w.text in _SPEAKER:  # ">>" đổi người nói trong phụ đề thủ công
            flush(w.start)
            continue
        cur.append(w)
        if nxt is None or nxt - w.start > gap or len(cur) >= max_words or SENT_END.search(w.text):
            flush(nxt)
    return chunks


def compute_chunk_slots(chunks: list[Chunk]) -> None:
    for i, c in enumerate(chunks):
        nxt = chunks[i + 1].start if i + 1 < len(chunks) else c.end + 1.0
        c.slot = max(nxt - c.start, 0.3)


def make_batches(chunks: list[Chunk], target: int = 50, slack: int = 12) -> list[list[Chunk]]:
    """Chia lô ~target chunk; cắt ở chỗ có dấu chấm câu hoặc khoảng ngừng dài nhất để không xé đôi câu."""
    out: list[list[Chunk]] = []
    i = 0
    while i < len(chunks):
        if len(chunks) - i <= target + slack:
            out.append(chunks[i:])
            break
        lo, hi = i + target - slack, i + target + slack
        cut = max(
            range(lo, hi + 1),
            key=lambda k: (SENT_END.search(chunks[k - 1].text) is not None, chunks[k].start - chunks[k - 1].start),
        )
        out.append(chunks[i:cut])
        i = cut
    return out
