"""Client gọi server OmniVoice (colab/omnivoice_server.py) — chạy trên GPU Colab, gọi qua tunnel."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import wave
from pathlib import Path

import aiohttp
import numpy as np


def _wav_to_float(data: bytes, sr: int) -> np.ndarray:
    with wave.open(io.BytesIO(data)) as w:
        src_sr = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
        if w.getnchannels() > 1:
            x = x.reshape(-1, w.getnchannels()).mean(axis=1)
    if src_sr != sr and len(x):
        n = int(len(x) * sr / src_sr)
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
    return x


class OmniVoiceError(RuntimeError):
    """Lỗi cấu hình / kết nối server OmniVoice — CLI in gọn, không traceback."""


class OmniVoiceTTS:
    def __init__(self, url: str, token: str, cache_dir: Path, sr: int, batch: int = 8, concurrency: int = 2):
        self.url = url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.cache_dir = cache_dir
        self.sr = sr
        self.batch = batch
        self.sem = asyncio.Semaphore(concurrency)
        self.voice_id = ""
        self.session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> OmniVoiceTTS:
        # tunnel Cloudflare cắt request > 100 s → lô nhỏ, timeout 95 s rồi thử lại
        self.session = aiohttp.ClientSession(headers=self.headers, timeout=aiohttp.ClientTimeout(total=95))
        try:
            info = await self._call("GET", "/health")
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            await self.session.close()
            raise OmniVoiceError(
                f"Không gọi được OmniVoice ở {self.url} ({type(e).__name__}). Notebook Colab còn chạy không? "
                "Colab ngắt thì Run all lại và dán URL mới vào .env"
            ) from None
        except Exception:
            await self.session.close()
            raise
        self.voice_id = info["voice_id"]
        return self

    async def __aexit__(self, *exc) -> None:
        if self.session:
            await self.session.close()

    async def _call(self, method: str, path: str, payload: dict | None = None) -> dict:
        assert self.session is not None
        for attempt in range(4):
            try:
                async with self.session.request(method, self.url + path, json=payload) as r:
                    if r.status == 401:
                        raise OmniVoiceError("OmniVoice từ chối: OMNIVOICE_TOKEN trong .env khác token notebook in ra")
                    r.raise_for_status()
                    return await r.json()
            except (aiohttp.ClientError, asyncio.TimeoutError):
                if attempt == 3:
                    raise
                await asyncio.sleep(2 * (attempt + 1))
        raise AssertionError("unreachable")

    async def estimate(self, texts: list[str]) -> list[float | None]:
        """Độ dài đọc tự nhiên (giây) — server tính theo công thức của OmniVoice, không tốn GPU."""
        if not texts:
            return []
        return (await self._call("POST", "/estimate", {"texts": texts}))["durations"]

    def _key(self, text: str, duration: float | None) -> Path:
        d = "auto" if duration is None else f"{duration:.2f}"
        return self.cache_dir / (hashlib.sha1(f"omni|{self.voice_id}|{d}|{text}".encode()).hexdigest() + ".wav")

    async def synth(self, items: list[tuple[str, float | None]]) -> list[np.ndarray]:
        """Sinh audio cho nhiều câu (text, duration ép | None); cache wav theo giọng + câu + duration."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        out: list[np.ndarray | None] = [None] * len(items)
        todo = []
        for i, (text, dur) in enumerate(items):
            p = self._key(text, dur)
            if p.exists():
                out[i] = _wav_to_float(p.read_bytes(), self.sr)
            else:
                todo.append(i)

        async def run(idx: list[int]) -> None:
            async with self.sem:
                payload = {"items": [{"text": items[i][0], "duration": items[i][1]} for i in idx]}
                res = await self._call("POST", "/tts", payload)
            for i, b64 in zip(idx, res["audios"], strict=True):
                data = base64.b64decode(b64)
                self._key(*items[i]).write_bytes(data)
                out[i] = _wav_to_float(data, self.sr)

        await asyncio.gather(*(run(todo[k : k + self.batch]) for k in range(0, len(todo), self.batch)))
        return [x if x is not None else np.zeros(0, np.float32) for x in out]
