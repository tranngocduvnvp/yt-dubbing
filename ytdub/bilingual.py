"""Phụ đề song ngữ đốt vào video: tiếng Việt ở trên (đậm, to hơn), tiếng Anh ở dưới — file ASS, ffmpeg/libass vẽ."""

from __future__ import annotations

from pathlib import Path

from .models import Segment

FONTS_DIR = Path(__file__).parent / "fonts"  # Noto Sans (OFL) — đủ dấu tiếng Việt, không phụ thuộc font máy
FONT = "Noto Sans"


def _ass_ts(t: float) -> str:
    cs = max(0, round(t * 100))
    h, cs = divmod(cs, 360_000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _clean(text: str) -> str:
    # { } mở khối lệnh ASS, \ là lệnh → thay; không viết hoa chữ đầu: nhiều câu nối tiếp câu trước
    return " ".join(text.replace("{", "(").replace("}", ")").replace("\\", "/").split())


def timings(segs: list[Segment], total: float | None = None, min_show: float = 0.8) -> list[tuple[float, float]]:
    """Mỗi câu hiện từ lúc tiếng gốc / giọng thuyết minh bắt đầu tới lúc cả hai xong, không đè câu sau."""
    out = []
    for i, s in enumerate(segs):
        start = min(s.start, s.placed_at) if s.dur else s.start
        end = max(s.end, s.placed_at + s.dur)
        end = max(end, start + min_show)
        if i + 1 < len(segs):
            nxt = segs[i + 1]
            nxt_start = min(nxt.start, nxt.placed_at) if nxt.dur else nxt.start
            end = min(end, nxt_start - 0.02)
        if total:
            end = min(end, total)
        out.append((start, max(end, start + 0.1)))
    return out


def write_ass(segs: list[Segment], path: Path, width: int, height: int, total: float | None = None) -> None:
    vi_size = round(height * 0.056)
    en_size = round(height * 0.046)
    outline = max(2, round(height / 300))
    margin_v = round(height * 0.05)
    margin_lr = round(width * 0.06)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, \
StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Bi,{FONT},{en_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,{outline},1,2,\
{margin_lr},{margin_lr},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    # một event / câu: dòng Việt (đậm, to, trắng) rồi \N dòng Anh (thường, nhỏ hơn, xám nhạt) → không bao giờ đè nhau
    vi_tag = f"{{\\b1\\fs{vi_size}\\c&H00FFFFFF&}}"
    en_tag = f"{{\\b0\\fs{en_size}\\c&H00D8D8D8&}}"
    lines = []
    for s, (a, b) in zip(segs, timings(segs, total), strict=True):
        vi, en = _clean(s.vi), _clean(s.en)
        if not (vi or en):
            continue
        text = "\\N".join(p for p in (vi and vi_tag + vi, en and en_tag + en) if p)
        lines.append(f"Dialogue: 0,{_ass_ts(a)},{_ass_ts(b)},Bi,,0,0,0,,{text}")
    path.write_text(head + "\n".join(lines) + "\n", "utf-8")
