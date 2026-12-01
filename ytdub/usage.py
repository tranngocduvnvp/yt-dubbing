"""Sổ token LLM đã dùng (dịch / rút gọn) — ghi nối từng lượt gọi API vào một file JSONL, cộng theo ngày khi cần xem.

Mỗi dòng: {"ts", "day", "model", "in", "out", "usd"} cho một lượt gọi API, hoặc {"ts", "day", "cache": 1} khi kết quả
lấy từ cache (không tốn tiền). Tiền tính ngay lúc gọi theo giá hiện tại → đổi giá sau này không làm đổi số cũ.
Ghi nối (O_APPEND) dòng ngắn nên `ytdub` (offline) và `ytdub serve` chạy cùng lúc vẫn an toàn.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path


class UsageLog:
    def __init__(self, path: Path, model: str, price_in: float, price_out: float):
        self.path = path
        self.model = model
        self.price_in = price_in  # USD / 1 triệu token vào
        self.price_out = price_out  # USD / 1 triệu token ra

    def _append(self, row: dict) -> None:
        now = time.time()
        row = {"ts": round(now, 1), "day": datetime.fromtimestamp(now).date().isoformat(), **row}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def record(self, tokens_in: int, tokens_out: int) -> None:
        usd = (tokens_in * self.price_in + tokens_out * self.price_out) / 1e6
        self._append({"model": self.model, "in": tokens_in, "out": tokens_out, "usd": round(usd, 8)})

    def cache_hit(self) -> None:
        self._append({"cache": 1})

    def summary(self, days: int = 7, today: date | None = None) -> dict:
        """Tổng từ trước tới nay + từng ngày trong `days` ngày gần nhất (ngày không dùng = 0)."""
        today = today or date.today()
        per: dict[str, dict] = {}
        total = _zero()
        if self.path.exists():
            for line in self.path.read_text("utf-8").splitlines():
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue  # dòng ghi dở (máy tắt ngang) → bỏ
                d = per.setdefault(r.get("day", ""), _zero())
                for acc in (d, total):
                    if r.get("cache"):
                        acc["cache_hits"] += 1
                    else:
                        acc["calls"] += 1
                        acc["tokens_in"] += r.get("in", 0)
                        acc["tokens_out"] += r.get("out", 0)
                        acc["usd"] += r.get("usd", 0.0)
        span = [(today - timedelta(days=k)).isoformat() for k in range(days)]
        return {
            "model": self.model,
            "price_in": self.price_in,
            "price_out": self.price_out,
            "since": min((k for k in per if k), default=None),
            "total": _round(total),
            "days": [{"day": k, **_round(per.get(k, _zero()))} for k in span],
        }


def _zero() -> dict:
    return {"calls": 0, "cache_hits": 0, "tokens_in": 0, "tokens_out": 0, "usd": 0.0}


def _round(d: dict) -> dict:
    return {**d, "usd": round(d["usd"], 6)}
