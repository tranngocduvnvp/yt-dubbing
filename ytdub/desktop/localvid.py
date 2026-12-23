"""Video có sẵn trên máy: nhận đường dẫn file, đọc thời lượng + ảnh bìa bằng ffmpeg (không cần mạng)."""
from __future__ import annotations

import base64
import hashlib
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlparse

from .. import audio

VIDEO_EXT = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".flv", ".wmv", ".ts", ".mpg", ".mpeg", ".3gp")


def resolve(raw: str) -> Path | None:
    """Ô nhập là đường dẫn file (có thể kèm ngoặc kép, dạng file://…) → Path; không phải → None."""
    s = (raw or "").strip().strip("'\"").strip()
    if not s or re.match(r"https?://", s, re.I):
        return None
    if s.lower().startswith("file://"):
        s = unquote(urlparse(s).path)
        if re.match(r"^/[A-Za-z]:/", s):  # file:///C:/… trên Windows
            s = s[1:]
    p = Path(s).expanduser()
    return p.resolve() if p.is_absolute() and p.is_file() else None


def is_local(url: str) -> bool:
    return bool(url) and not re.match(r"[a-z]+://", url, re.I) and Path(url).is_absolute()


def _duration(path: Path) -> float:
    r = subprocess.run([audio.ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True,
                       errors="ignore")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
    if not m:
        if "Invalid data" in r.stderr or "No such file" in r.stderr:
            raise RuntimeError("File này không phải video hoặc bị hỏng")
        return 0.0
    if not re.search(r"Stream #.*Audio", r.stderr):
        raise RuntimeError("Video không có tiếng, không có gì để thuyết minh")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def _thumb(path: Path, at: float) -> str:
    """Ảnh bìa nhỏ dạng data: URL (giao diện + thư viện hiện thẳng, khỏi thêm đường tải ảnh)."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "t.jpg"
        subprocess.run([audio.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", str(path),
                        "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "5", "-y", str(out)],
                       capture_output=True, timeout=60)
        if out.exists() and out.stat().st_size > 500:
            return "data:image/jpeg;base64," + base64.b64encode(out.read_bytes()).decode()
    return ""


def info(path: Path) -> dict:
    """Thông tin giống yt-dlp đủ cho trang Dịch video (id ổn định theo đường dẫn + cỡ file)."""
    st = path.stat()
    key = hashlib.sha1(f"{path}|{st.st_size}".encode()).hexdigest()[:12]
    dur = _duration(path)
    return {"id": key, "extractor_key": "Local", "title": path.stem, "duration": dur or None, "uploader": "",
            "thumbnail": _thumb(path, min(3.0, dur / 3) if dur else 0), "webpage_url": str(path)}
