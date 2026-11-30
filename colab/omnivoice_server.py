"""Server TTS OmniVoice cho ytdub (chạy trên GPU: Google Colab hoặc máy riêng).

    python omnivoice_server.py --ref-audio ref.wav --ref-text "lời của ref.wav" --token BI_MAT --port 8000

API (mọi request cần header `Authorization: Bearer <token>`):
    GET  /health                       → {ok, voice_id, sr, num_step}
    POST /estimate {texts: [...]}      → {durations: [giây | null]}   độ dài đọc tự nhiên, không tốn GPU
    POST /tts {items: [{text, duration?, speed?}], num_step?}
                                       → {sr, audios: [wav PCM16 base64]}
`duration` ép đúng độ dài câu (giây) — ytdub dùng để khớp khung hình; `speed` > 1 đọc nhanh hơn.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import threading
import time

import numpy as np
import soundfile as sf
import torch
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException
from omnivoice import OmniVoice
from pydantic import BaseModel

MAX_BATCH = 8


class Item(BaseModel):
    text: str
    duration: float | None = None
    speed: float | None = None


class TTSReq(BaseModel):
    items: list[Item]
    num_step: int | None = None


class EstReq(BaseModel):
    texts: list[str]


def build_app(model: OmniVoice, prompt, voice_id: str, token: str, language: str, num_step: int) -> FastAPI:
    app = FastAPI(title="omnivoice-ytdub")
    lock = threading.Lock()  # một GPU → sinh tuần tự, gom lô trong từng request
    frame_rate = model.audio_tokenizer.config.frame_rate
    n_ref = prompt.ref_audio_tokens.size(-1)

    def auth(authorization: str = Header(default="")) -> None:
        if token and authorization != f"Bearer {token}":
            raise HTTPException(401, "sai token")

    @app.get("/health", dependencies=[Depends(auth)])
    def health() -> dict:
        return {"ok": True, "voice_id": voice_id, "sr": model.sampling_rate, "num_step": num_step,
                "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu"}

    @app.post("/estimate", dependencies=[Depends(auth)])
    def estimate(req: EstReq) -> dict:
        out = []
        for t in req.texts:
            try:  # cùng công thức OmniVoice dùng nội bộ khi không đặt duration
                out.append(model._estimate_target_tokens(t, prompt.ref_text, n_ref) / frame_rate)
            except Exception:
                out.append(None)
        return {"durations": out}

    @app.post("/tts", dependencies=[Depends(auth)])
    def tts(req: TTSReq) -> dict:
        audios: list[str] = []
        for i in range(0, len(req.items), MAX_BATCH):
            part = req.items[i : i + MAX_BATCH]
            # OmniVoice nhận list có None cho duration, nhưng speed None trong list làm nó lỗi → thay bằng 1.0
            durs = [it.duration for it in part]
            speeds = [it.speed or 1.0 for it in part]
            with lock:
                t0 = time.time()
                wavs = model.generate(
                    text=[it.text for it in part],
                    language=language,
                    voice_clone_prompt=prompt,
                    duration=durs if any(d is not None for d in durs) else None,
                    speed=speeds if any(s != 1.0 for s in speeds) else None,
                    num_step=req.num_step or num_step,
                )
            secs = sum(len(w) for w in wavs) / model.sampling_rate
            print(f"[tts] {len(part)} câu · {secs:.1f}s audio trong {time.time() - t0:.1f}s", flush=True)
            for w in wavs:
                buf = io.BytesIO()
                sf.write(buf, np.asarray(w, dtype=np.float32), model.sampling_rate, format="WAV", subtype="PCM_16")
                audios.append(base64.b64encode(buf.getvalue()).decode())
        return {"sr": model.sampling_rate, "audios": audios}

    return app


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--ref-audio", required=True, help="giọng mẫu tiếng Việt 3–10 s")
    p.add_argument("--ref-text", default=None, help="lời của giọng mẫu (bỏ trống → Whisper tự nghe)")
    p.add_argument("--token", default="")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--language", default="vi")
    p.add_argument("--num-step", type=int, default=32, help="32 = chuẩn, 16 = nhanh gấp đôi, hơi kém hơn")
    p.add_argument("--model", default="k2-fsa/OmniVoice")
    a = p.parse_args()

    dev = "cuda:0" if torch.cuda.is_available() else "cpu"
    print(f"[load] {a.model} trên {dev}…", flush=True)
    model = OmniVoice.from_pretrained(
        a.model, device_map=dev, dtype=torch.float16 if dev != "cpu" else torch.float32, load_asr=a.ref_text is None
    )
    prompt = model.create_voice_clone_prompt(ref_audio=a.ref_audio, ref_text=a.ref_text)
    with open(a.ref_audio, "rb") as f:
        voice_id = hashlib.sha1(f.read() + (prompt.ref_text or "").encode()).hexdigest()[:12]
    print(f"[voice] {voice_id} · lời mẫu: {prompt.ref_text!r}", flush=True)
    model.generate(text="Xin chào.", language=a.language, voice_clone_prompt=prompt, num_step=a.num_step)  # warmup
    print(f"[ready] http://{a.host}:{a.port}", flush=True)
    uvicorn.run(build_app(model, prompt, voice_id, a.token, a.language, a.num_step), host=a.host, port=a.port,
                log_level="warning")


if __name__ == "__main__":
    main()
