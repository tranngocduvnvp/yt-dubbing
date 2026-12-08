"""Phụ đề song ngữ đốt vào video: tiếng Việt ở trên (đậm, to hơn), tiếng Anh ở dưới — file ASS, ffmpeg/libass vẽ."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .models import Segment

FONTS_DIR = Path(__file__).parent / "fonts"  # Noto Sans (OFL) — đủ dấu tiếng Việt, không phụ thuộc font máy
FONT = "Noto Sans"
CJK_FONT = "Noto Sans SC"  # fonts/NotoSansSC-Regular.otf (OFL) — chữ Hán / kana của dòng phụ đề gốc


def _ass_ts(t: float) -> str:
    cs = max(0, round(t * 100))
    h, cs = divmod(cs, 360_000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _clean(text: str) -> str:
    # { } mở khối lệnh ASS, \ là lệnh → thay; không viết hoa chữ đầu: nhiều câu nối tiếp câu trước
    return " ".join(text.replace("{", "(").replace("}", ")").replace("\\", "/").split())


def wrap_cjk(text: str, per_line: int) -> str:
    """Chia chữ viết liền thành các dòng đều nhau (≤ per_line chữ), ưu tiên ngắt ngay sau dấu câu."""
    n = len(text)
    if n <= per_line:
        return text
    k = -(-n // per_line)  # số dòng
    size = -(-n // k)
    out, i = [], 0
    while i < n:
        j = min(n, i + size)
        if j < n:  # lùi / tiến tối đa 4 chữ để ngắt sau dấu câu
            best = next((p for p in range(j, max(i + 1, j - 4), -1) if text[p - 1] in "，。！？、；：,.!?;:"), None)
            j = best or j
        out.append(text[i:j])
        i = j
    return "\\N".join(out)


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


@dataclass
class SubStyle:
    """Kiểu phụ đề đốt vào video. mode: bi (Việt trên, Anh dưới) | vi | en | none."""

    mode: str = "bi"
    size: int = 100  # % so với cỡ mặc định (Việt 5.6 % chiều cao khung hình, Anh 4.6 %)
    pos: int = 5  # khoảng cách tới mép dưới, % chiều cao
    box: bool = False  # nền hộp đen mờ thay cho viền chữ
    lang: str = "en"  # ngôn ngữ dòng phụ đề gốc (zh / ja → font chữ Hán)

    @classmethod
    def from_dict(cls, d: dict | None) -> SubStyle:
        d = d or {}
        mode = d.get("sub", d.get("mode", "bi"))
        return cls(
            mode=mode if mode in ("bi", "vi", "en", "none") else "bi",
            size=int(min(200, max(50, float(d.get("size", 100))))),
            pos=int(min(45, max(1, float(d.get("pos", 5))))),
            box=bool(d.get("box", False)),
            lang=str(d.get("lang") or "en"),
        )


def write_ass(segs: list[Segment], path: Path, width: int, height: int, total: float | None = None,
              style: SubStyle | None = None) -> None:
    st = style or SubStyle()
    k = st.size / 100
    vi_size = round(height * 0.056 * k)
    en_size = round(height * 0.046 * k)
    outline = max(2, round(height / 300 * min(k, 1.4)))
    margin_v = round(height * st.pos / 100)
    margin_lr = round(width * 0.06)
    # BorderStyle 3 = hộp nền (màu BackColour, viền = độ dày lề hộp); 1 = viền chữ + bóng
    border, back, shadow = (3, "&H60000000", 0) if st.box else (1, "&H80000000", 1)
    box_pad = max(4, round(height / 120)) if st.box else outline
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, \
StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Bi,{FONT},{en_size},&H00FFFFFF,&H00FFFFFF,{back if st.box else "&H00000000"},{back},0,0,0,0,100,100,0,0,\
{border},{box_pad},{shadow},2,{margin_lr},{margin_lr},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    # một event / câu: dòng Việt (đậm, to, trắng) rồi \N dòng Anh (thường, nhỏ hơn, xám nhạt) → không bao giờ đè nhau
    vi_tag = f"{{\\b1\\fs{vi_size}\\c&H00FFFFFF&}}"
    en_tag = f"{{\\b0\\fs{en_size}\\c&H00D8D8D8&}}"
    if st.mode == "en":  # chỉ tiếng gốc → dòng chính: to, trắng
        en_tag = f"{{\\b0\\fs{vi_size}\\c&H00FFFFFF&}}"
    if st.lang in ("zh", "ja", "yue"):
        en_tag = en_tag[:-1] + f"\\fn{CJK_FONT}}}"
        vi_tag = vi_tag[:-1] + f"\\fn{FONT}}}"
    cjk = st.lang in ("zh", "ja", "yue")
    # libass chỉ xuống dòng ở dấu cách → chữ Hán viết liền tràn khung; tự ngắt theo số chữ vừa một dòng
    per_line = max(8, int((width - 2 * margin_lr) / ((vi_size if st.mode == "en" else en_size) * 1.02)))
    lines = []
    for s, (a, b) in zip(segs, timings(segs, total), strict=True):
        vi = _clean(s.vi) if st.mode in ("bi", "vi") else ""
        en = _clean(s.en) if st.mode in ("bi", "en") else ""
        if cjk and en:
            en = wrap_cjk(en, per_line)
        if not (vi or en):
            continue
        text = "\\N".join(p for p in (vi and vi_tag + vi, en and en_tag + en) if p)
        lines.append(f"Dialogue: 0,{_ass_ts(a)},{_ass_ts(b)},Bi,,0,0,0,,{text}")
    path.write_text(head + "\n".join(lines) + "\n", "utf-8")
