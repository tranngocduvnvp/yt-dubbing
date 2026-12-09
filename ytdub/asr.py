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
    # Opus 32 kbps: ~0.25 MB / phút (FLAC ~2 MB) → gửi lên Colab qua tunnel nhanh; Whisper nghe không kém đi
    codec = ["-c:a", "libopus", "-b:a", "32k"] if out.suffix == ".ogg" else ["-c:a", "flac"]
    subprocess.run([*cmd, *codec, str(out)], check=True)
    return out


async def health(url: str, token: str = "") -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
        async with s.get(url.rstrip("/") + "/health", headers=headers) as r:
            if r.status == 401:
                raise AsrError("Server Whisper từ chối: sai token")
            r.raise_for_status()
            return await r.json(content_type=None)


async def _read(r: aiohttp.ClientResponse) -> dict:
    try:
        data = await r.json(content_type=None)
    except Exception:  # noqa: BLE001  (Cloudflare trả trang HTML khi lỗi)
        data = {}
    if r.status == 401:
        raise AsrError("Server Whisper từ chối: sai token")
    if r.status != 200:
        raise AsrError(f"Server Whisper lỗi: {data.get('error') or f'HTTP {r.status}'}")
    return data


async def transcribe(url: str, token: str, audio_file: Path, language: str = "auto", vad: bool = True) -> dict:
    """Gửi audio lên server rồi chờ kết quả. Dùng /jobs (gửi việc, hỏi lại) — qua Cloudflare Tunnel (Colab) request
    quá 100 s bị cắt. Server bản cũ không có /jobs → gọi thẳng /transcribe."""
    base = url.rstrip("/")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    params = {"language": language or "auto", "vad": "1" if vad else "0"}
    body = audio_file.read_bytes()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3 * 3600, sock_read=120)) as s:
            async with s.post(base + "/jobs", params=params, data=body,
                              headers={**headers, "Content-Type": "application/octet-stream"}) as r:
                if r.status == 404:
                    jid = None
                else:
                    jid = (await _read(r))["id"]
            if jid is None:
                async with s.post(base + "/transcribe", params=params, data=body,
                                  headers={**headers, "Content-Type": "application/octet-stream"},
                                  timeout=aiohttp.ClientTimeout(total=3 * 3600)) as r:
                    return await _read(r)
            fails = 0
            while True:
                await asyncio.sleep(3)
                try:
                    async with s.get(f"{base}/jobs/{jid}", headers=headers) as r:
                        j = await _read(r)
                    fails = 0
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    fails += 1  # tunnel chập chờn một nhịp → hỏi lại
                    if fails > 10:
                        raise
                    continue
                if j.get("state") == "done":
                    return j["result"]
                if j.get("state") == "error":
                    raise AsrError(f"Server Whisper lỗi: {j.get('error')}")
    except (aiohttp.ClientConnectionError, asyncio.TimeoutError) as e:
        raise AsrError(f"Không gọi được server Whisper ở {url} ({type(e).__name__}) — chạy asr/run.sh "
                       "hoặc notebook colab/whisper_colab.ipynb") from None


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
