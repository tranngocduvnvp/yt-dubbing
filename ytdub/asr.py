"""Client server nhận giọng nói (asr/whisper_server.py): video không có phụ đề → chữ có mốc thời gian → Chunk.

Âm thanh tách ra FLAC 16 kHz mono trước khi gửi (nhỏ ~10 lần so với video, Whisper dùng đúng 16 kHz).
"""

from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path

import aiohttp

from . import audio
from .models import Chunk

LANG_NAMES = {"en": "tiếng Anh", "zh": "tiếng Trung", "ja": "tiếng Nhật", "ko": "tiếng Hàn", "fr": "tiếng Pháp",
              "de": "tiếng Đức", "es": "tiếng Tây Ban Nha", "ru": "tiếng Nga", "th": "tiếng Thái", "yue": "tiếng Quảng Đông"}
NO_SPACE = {"zh", "ja", "yue", "th"}  # ngôn ngữ viết liền, không cách giữa các từ
SENT_END = re.compile(r"[.!?…。！？][\"'”’)\]」』]*$")


class AsrError(RuntimeError):
    """Lỗi gọi server ASR — hiện gọn một dòng."""


def joiner(lang: str) -> str:
    return "" if lang in NO_SPACE else " "


def extract_audio(video: Path, out: Path, until: float | None = None) -> Path:
    cmd = [audio.ffmpeg_exe(), "-y", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000"]
    if until:
        cmd += ["-t", f"{until:.3f}"]
    subprocess.run([*cmd, "-c:a", "flac", str(out)], check=True)
    return out


async def health(url: str, token: str = "") -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
        async with s.get(url.rstrip("/") + "/health", headers=headers) as r:
            if r.status == 401:
                raise AsrError("Server Whisper từ chối: sai token")
            r.raise_for_status()
            return await r.json(content_type=None)


async def transcribe(url: str, token: str, audio_file: Path, language: str = "auto") -> dict:
    headers = {"Content-Type": "application/octet-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3 * 3600)) as s:
            async with s.post(url.rstrip("/") + "/transcribe", params={"language": language or "auto"},
                              data=audio_file.read_bytes(), headers=headers) as r:
                data = await r.json(content_type=None)
                if r.status == 401:
                    raise AsrError("Server Whisper từ chối: sai token")
                if r.status != 200:
                    raise AsrError(f"Server Whisper lỗi: {data.get('error') or r.status}")
                return data
    except (aiohttp.ClientConnectionError, asyncio.TimeoutError) as e:
        raise AsrError(f"Không gọi được server Whisper ở {url} ({type(e).__name__}) — chạy asr/run.sh") from None


def to_chunks(result: dict, lang: str, gap: float = 0.6, max_units: int = 12, max_chars: int = 22) -> list[Chunk]:
    """Kết quả Whisper → mẩu ngắn (như mẩu phụ đề YouTube): cắt ở chỗ ngừng > gap, dấu hết câu, hết đoạn Whisper,
    hoặc quá dài (tiếng viết liền: max_chars chữ; tiếng có cách: max_units từ)."""
    j = joiner(lang)
    chunks: list[Chunk] = []
    for seg in result.get("segments") or []:
        words = [w for w in seg.get("words") or [] if str(w.get("word", "")).strip()]
        if not words:  # đoạn không có mốc từng từ → cả đoạn một mẩu
            if str(seg.get("text", "")).strip():
                chunks.append(Chunk(len(chunks), seg["start"], seg["end"], seg["text"].strip()))
            continue
        cur: list[dict] = []
        for i, w in enumerate(words):
            cur.append(w)
            text = j.join(x["word"].strip() for x in cur)
            nxt = words[i + 1] if i + 1 < len(words) else None
            long = len(text) >= max_chars if not j else len(cur) >= max_units
            comma = not j and len(text) >= 10 and w["word"].strip()[-1:] in "，,、；;："  # tiếng viết liền: cắt ở dấu phẩy
            if nxt is None or nxt["start"] - w["end"] > gap or long or comma or SENT_END.search(w["word"].strip()):
                chunks.append(Chunk(len(chunks), cur[0]["start"], cur[-1]["end"], text))
                cur = []
    return chunks
