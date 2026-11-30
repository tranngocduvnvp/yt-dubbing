"""edge-tts + xử lý audio qua ffmpeg (dùng ffmpeg hệ thống, không có thì lấy bản tĩnh của imageio-ffmpeg)."""

from __future__ import annotations

import asyncio
import hashlib
import random
import shutil
import subprocess
import wave
from pathlib import Path

import edge_tts
import numpy as np


def ffmpeg_exe() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def _alt_text(text: str) -> str:
    t = text.rstrip()
    return t.rstrip(".!?…;,") if t and t[-1] in ".!?…;," else t + "."


def synth_variants(text: str, rate: int) -> list[tuple[str, int]]:
    """Các biến thể (câu, rate) để gọi lại khi edge-tts từ chối.

    Dịch vụ hay đóng kết nối (1006, "received: turn.start, response") với vài tổ hợp câu + rate cụ thể, gọi lại y hệt
    vẫn hỏng; chỉ cần đổi rate 2–3% hoặc bỏ / thêm dấu câu cuối là đọc được. Khác biệt đó tai không nghe ra.
    """
    alt = _alt_text(text)
    return [(text, rate), (text, rate), (alt, rate), (text, rate + 2), (alt, rate + 2), (text, rate + 3),
            (alt, rate + 4), (text, rate - 2), (alt, rate + 1), (text, rate + 5)]


async def synth(text: str, voice: str, rate: int, cache_dir: Path) -> Path:
    """Gọi edge-tts, cache mp3 theo (voice, rate, text) gốc."""
    key = hashlib.sha1(f"{voice}|{rate}|{text}".encode()).hexdigest()
    path = cache_dir / f"{key}.mp3"
    if path.exists() and path.stat().st_size > 0:
        return path
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    variants = synth_variants(text, rate)
    for attempt, (t, r) in enumerate(variants):
        try:
            # có lúc treo ở bước kết nối → tự cắt sau 45 s để vòng thử lại chạy
            await asyncio.wait_for(edge_tts.Communicate(t, voice, rate=f"{r:+d}%").save(str(tmp)), 45)
            if tmp.stat().st_size == 0:
                raise RuntimeError("edge-tts trả audio rỗng")
            tmp.replace(path)
            return path
        except Exception:
            if attempt == len(variants) - 1:
                raise
            await asyncio.sleep(min(0.5 * 2**attempt, 8) + random.random())
    raise AssertionError("unreachable")


def decode(path: Path, sr: int) -> np.ndarray:
    out = subprocess.run(
        [ffmpeg_exe(), "-v", "error", "-i", str(path), "-f", "s16le", "-ac", "1", "-ar", str(sr), "-"],
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(out, np.int16).astype(np.float32) / 32768


def trim_silence(x: np.ndarray, sr: int, thr: float = 0.02, pad: float = 0.03) -> np.ndarray:
    idx = np.flatnonzero(np.abs(x) > thr)
    if idx.size == 0:
        return x[:0]
    a = max(int(idx[0]) - int(pad * sr), 0)
    b = min(int(idx[-1]) + int(pad * sr), len(x))
    return x[a:b]


def write_wav(path: Path, x: np.ndarray, sr: int) -> None:
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def mux(
    video: Path,
    voice: Path,
    out: Path,
    orig_volume: float = 1.0,
    voice_volume: float = 1.0,
    duck: bool = True,
    until: float | None = None,
) -> None:
    """Ghép giọng thuyết minh vào video. duck=True: tiếng gốc tự nhỏ đi khi có giọng thuyết minh (sidechain)."""
    pre_v = f"aresample=48000,aformat=channel_layouts=stereo,volume={voice_volume}"
    pre_o = f"aresample=48000,aformat=channel_layouts=stereo,volume={orig_volume}"
    if duck:
        fc = (
            f"[1:a]{pre_v},asplit=2[sc][v];[0:a]{pre_o}[o];"
            "[o][sc]sidechaincompress=threshold=0.02:ratio=12:attack=20:release=500[d];"
            "[d][v]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]"
        )
    else:
        fc = f"[1:a]{pre_v}[v];[0:a]{pre_o}[o];[o][v]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]"
    cmd = [ffmpeg_exe(), "-y", "-v", "error", "-i", str(video), "-i", str(voice), "-filter_complex", fc]
    cmd += ["-map", "0:v:0", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k"]
    if until:
        cmd += ["-t", f"{until:.3f}"]
    subprocess.run([*cmd, str(out)], check=True)
