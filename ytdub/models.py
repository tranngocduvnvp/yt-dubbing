from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Word:
    start: float  # giây
    text: str


@dataclass
class Chunk:
    """Mẩu phụ đề ngắn, cắt theo khoảng ngừng / dấu câu / số từ."""

    id: int
    start: float
    end: float
    text: str
    slot: float = 0.0  # từ start tới start của chunk sau


@dataclass
class Segment:
    """Một câu thuyết minh: nhóm chunk liên tiếp + bản dịch + audio đã khớp."""

    id: int
    start: float
    end: float
    en: str
    vi: str = ""
    chunk_ids: list[int] = field(default_factory=list)
    slot: float = 0.0  # thời gian được phép nói: start → start câu sau
    rate: int = 0  # edge-tts rate (%)
    shortened: bool = False
    tts_failed: bool = False  # edge-tts hỏng hết các lần thử → câu này im lặng
    dur: float = 0.0
    placed_at: float = 0.0
    audio: Any = field(default=None, repr=False)

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "slot": round(self.slot, 3),
            "en": self.en,
            "vi": self.vi,
            "rate": self.rate,
            "shortened": self.shortened,
            "tts_failed": self.tts_failed,
            "dur": round(self.dur, 3),
            "placed_at": round(self.placed_at, 3),
            "drift": round(self.placed_at - self.start, 3),
        }
