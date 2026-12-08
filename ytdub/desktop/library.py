"""Thư viện video đã thuyết minh: đọc lại những gì `ytdub serve` (xem trực tiếp) và `ytdub URL` (offline) đã lưu
trong work/<id>/ — không gọi mạng, không gọi LLM.

- Xem trực tiếp: work/<id>/live/captions.json (tiêu đề, độ dài) + mỗi cửa sổ xong một thư mục w###_<hash>/segs.json.
  Đổi giọng / tham số thì cùng cửa sổ có nhiều thư mục → lấy bản mới nhất.
- Offline: work/<id>/segments.json (+ out/<id>*.mp4).
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from .. import bilingual
from ..models import Segment

VID_RE = re.compile(r"^[A-Za-z0-9_-]{6,48}$")  # YouTube: 11 ký tự; nguồn khác: "<nền tảng>-<id>"


def _read_json(p: Path):
    try:
        return json.loads(p.read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _live_segments(d: Path) -> tuple[list[dict], float]:
    """(câu, mtime mới nhất) từ các cửa sổ đã lưu; mỗi cửa sổ lấy bản mới nhất."""
    best: dict[str, tuple[float, Path]] = {}
    for meta in d.glob("w*_*/segs.json"):
        idx = meta.parent.name.split("_", 1)[0]
        mt = meta.stat().st_mtime
        if idx not in best or mt > best[idx][0]:
            best[idx] = (mt, meta)
    segs: list[dict] = []
    for _, meta in best.values():
        segs += _read_json(meta) or []
    segs.sort(key=lambda s: s.get("start", 0))
    return segs, max((m for m, _ in best.values()), default=0.0)


def live_segments_with_audio(d: Path) -> list[tuple[dict, Path | None]]:
    """Như _live_segments nhưng kèm file wav từng câu (None nếu câu đó không có giọng)."""
    best: dict[str, tuple[float, Path]] = {}
    for meta in d.glob("w*_*/segs.json"):
        idx = meta.parent.name.split("_", 1)[0]
        mt = meta.stat().st_mtime
        if idx not in best or mt > best[idx][0]:
            best[idx] = (mt, meta)
    out: list[tuple[dict, Path | None]] = []
    for _, meta in best.values():
        for s in _read_json(meta) or []:
            wav = meta.parent / f"{s.get('id')}.wav"
            out.append((s, wav if wav.exists() else None))
    out.sort(key=lambda r: r[0].get("start", 0))
    return out


def _dir_size(d: Path) -> int:
    n = 0
    for p in d.rglob("*"):
        try:
            if p.is_file():
                n += p.stat().st_size
        except OSError:
            pass
    return n


def _covered(segs: list[dict]) -> float:
    """Số giây video đã có bản dịch (gộp các khoảng câu, bỏ phần chồng)."""
    spans = sorted((s["start"], max(s["end"], s["start"] + s.get("slot", 0))) for s in segs)
    total, cur_a, cur_b = 0.0, None, None
    for a, b in spans:
        if cur_b is None or a > cur_b + 3:  # khoảng hở > 3 s = chưa dịch
            if cur_b is not None:
                total += cur_b - cur_a
            cur_a, cur_b = a, b
        else:
            cur_b = max(cur_b, b)
    if cur_b is not None:
        total += cur_b - cur_a
    return total


def load_segments(work: Path, vid: str) -> tuple[list[dict], str]:
    d = work / vid
    segs, _ = _live_segments(d / "live")
    if segs:
        return segs, "live"
    off = _read_json(d / "segments.json")
    return (off or []), "offline"


def summarize(work: Path, out: Path, vid: str, with_size: bool = True) -> dict | None:
    d = work / vid
    if not d.is_dir() or not VID_RE.match(vid):
        return None
    caps = _read_json(d / "live/captions.json") or {}
    meta = _read_json(d / "meta.json") or {}
    live, live_mtime = _live_segments(d / "live")
    offline = _read_json(d / "segments.json") or []
    segs = live or offline
    outputs = sorted(str(p) for p in out.glob(f"{vid}.*mp4") if ".part." not in p.name) if out.is_dir() else []
    if not segs and not caps and not outputs:
        return None
    duration = float(caps.get("duration") or meta.get("duration") or 0) or (
        max((s["end"] for s in segs), default=0.0))
    stamps = [p.stat().st_mtime for p in (d / "live/captions.json", d / "segments.json") if p.exists()]
    first = min(stamps, default=d.stat().st_mtime)
    last = max([live_mtime, *stamps, d.stat().st_mtime])
    covered = _covered(segs) if segs else 0.0
    return {
        "id": vid,
        "title": caps.get("title") or meta.get("title") or "",
        "author": meta.get("author") or "",
        "duration": round(duration, 1),
        "sentences": len(segs),
        "progress": round(min(1.0, covered / duration), 3) if duration else (1.0 if segs else 0.0),
        "source": "live" if live else ("offline" if offline else "none"),
        "has_live": bool(live),
        "has_offline": bool(offline),
        "outputs": outputs,
        "caption_kind": caps.get("kind") or ("whisper" if meta.get("source") == "asr" else ""),
        "lang": meta.get("lang") or "en",
        "platform": meta.get("platform") or "",
        "thumbnail": meta.get("thumbnail") or "",
        "url": meta.get("url") or "",
        "first_seen": first,
        "last_seen": last,
        "size": _dir_size(d) if with_size else None,
        "preview": next((s["vi"] for s in segs if s.get("vi", "").strip()), ""),
    }


def list_videos(work: Path, out: Path) -> list[dict]:
    if not work.is_dir():
        return []
    items = [summarize(work, out, d.name) for d in work.iterdir() if d.is_dir() and VID_RE.match(d.name)]
    return sorted((x for x in items if x), key=lambda x: -x["last_seen"])


def transcript(work: Path, vid: str) -> dict:
    segs, source = load_segments(work, vid)
    objs = [Segment(id=s.get("id", i), start=s["start"], end=s["end"], en=s.get("en", ""), vi=s.get("vi", ""),
                    dur=s.get("dur", 0.0),
                    # bản live ghi segs.json trước khi đặt câu (placed_at = 0) → coi như nói đúng mốc
                    placed_at=s["start"] if source == "live" else s.get("placed_at", s["start"]))
            for i, s in enumerate(segs)]
    shows = bilingual.timings(objs, None) if objs else []
    return {
        "id": vid,
        "source": source,
        "segments": [{"start": round(s.start, 2), "end": round(s.end, 2), "show": [round(a, 2), round(b, 2)],
                      "vi": s.vi, "en": s.en} for s, (a, b) in zip(objs, shows, strict=True)],
    }


def _srt_ts(t: float) -> str:
    ms = max(0, round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _clock(t: float) -> str:
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def export(tr: dict, fmt: str, title: str = "") -> tuple[str, str]:
    """(tên đuôi file, nội dung). fmt: srt_vi | srt_en | srt_bi | txt | md."""
    segs = tr["segments"]
    if fmt.startswith("srt_"):
        lang = fmt[4:]
        rows, n = [], 0
        for s in segs:
            text = {"vi": s["vi"], "en": s["en"], "bi": f"{s['vi']}\n{s['en']}"}.get(lang)
            if text is None:
                raise ValueError("định dạng")
            if not text.strip():
                continue
            n += 1
            a, b = s["show"]
            rows += [str(n), f"{_srt_ts(a)} --> {_srt_ts(b)}", text.strip(), ""]
        return f".{lang}.srt", "\n".join(rows)
    if fmt == "txt":
        head = [title, ""] if title else []
        return ".txt", "\n".join(head + [f"[{_clock(s['start'])}] {s['vi']}" for s in segs if s["vi"].strip()]) + "\n"
    if fmt == "md":
        rows = [f"# {title or tr['id']}", "", f"https://www.youtube.com/watch?v={tr['id']}", ""]
        for s in segs:
            rows += [f"**[{_clock(s['start'])}]** {s['vi']}  ", f"_{s['en']}_", ""]
        return ".md", "\n".join(rows)
    raise ValueError("định dạng")


def delete(work: Path, vid: str) -> int:
    """Xoá work/<id> (phụ đề, bản dịch, giọng, video tải về). Trả số byte đã giải phóng."""
    if not VID_RE.match(vid):
        raise ValueError("video id")
    d = (work / vid).resolve()
    if d.parent != work.resolve() or not d.is_dir():
        raise FileNotFoundError(vid)
    n = _dir_size(d)
    shutil.rmtree(d)
    return n
