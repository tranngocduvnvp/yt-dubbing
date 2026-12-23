"""Server TTS Bambu Breeze (huggingface.co/Achilles822/bambu-breeze) — cùng API với omnivoice_server.py, nên ytdub cắm
vào y như OmniVoice (TTS_ENGINE=omnivoice, OMNIVOICE_URL=http://127.0.0.1:8001).

    hf download Achilles822/bambu-breeze --local-dir ~/models/bambu-breeze --exclude "weights/bambu.pth" \
        --exclude "weights/asr_aligner.pth" --exclude "samples/*"
    python bambu_server.py --model-dir ~/models/bambu-breeze --voice vi_nu2_bac --port 8001

Khác OmniVoice: không clone giọng — chọn 1 trong 10 giọng có sẵn (--voice, xem voices/voices.json).
Bambu là StyleTTS 2 / Kokoro: bộ dự đoán độ dài cho biết mỗi âm vị kéo bao nhiêu khung → /estimate chỉ chạy BERT +
bộ dự đoán (rẻ, không sinh âm thanh), còn `duration` ép được gần đúng tuyệt đối bằng cách giải `speed` sao cho tổng
khung (làm tròn từng âm vị như model) bằng đúng độ dài cần.

Thiết bị: --device auto → CUDA nếu có (sinh bằng PyTorch fp16, theo lô), không thì CPU (sinh bằng ONNX, chạy song song
--workers câu; bộ dự đoán độ dài vẫn chạy PyTorch trên CPU).

API (header `Authorization: Bearer <token>` nếu đặt --token):
    GET  /health                       → {ok, voice_id, sr, num_step, gpu, voices}
    POST /estimate {texts: [...]}      → {durations: [giây | null]}
    POST /tts {items: [{text, duration?, speed?}]}
                                       → {sr, audios: [wav PCM16 base64]}
"""

from __future__ import annotations

import argparse
import base64
import collections
import io
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

SR = 24000
GAP = 0.12  # giây lặng chèn giữa các mảnh khi một câu dài bị cắt làm nhiều mảnh
EDGE = 0.04  # giây lặng giữ lại ở hai đầu phần có lời (model tự sinh ~0.3 s lặng mỗi đầu → cắt bớt)
MIN_SPEED, MAX_SPEED = 0.5, 2.0
GPU_BUCKET = 48


class Item(BaseModel):
    text: str
    duration: float | None = None
    speed: float | None = None


class TTSReq(BaseModel):
    items: list[Item]
    num_step: int | None = None  # OmniVoice có, Bambu không dùng — nhận cho khớp client


class EstReq(BaseModel):
    texts: list[str]


class Bambu:
    """Nạp model; durations() = BERT + bộ dự đoán độ dài; render() = sinh âm thanh theo (ids, speed)."""

    def __init__(self, root: Path, voice: str, device: str, workers: int, threads: int):
        self.root = root
        sys.path[:0] = [str(root / "code"), str(root / "code" / "src"), str(root / "code" / "stubs")]
        from bambu_server import BambuServer  # code của repo model (code/bambu_server.py), không phải file này

        if voice not in {p.stem for p in (root / "voices").glob("*.npy")}:
            raise SystemExit(f"không có giọng {voice!r} trong {root / 'voices'}")
        self.voice, self.device = voice, device
        cwd = os.getcwd()
        os.chdir(root)  # BambuServer đọc config.yml / PLBERT theo đường dẫn tương đối
        try:
            self.tts = BambuServer("weights/bambu-breeze-v1-fp16.safetensors", "config.yml", "voices", compile=False,
                                   device=device)
        finally:
            os.chdir(cwd)
        self.ref = self.tts.voices[voice]  # [256]
        self.ref_np = self.ref.float().cpu().numpy().reshape(1, 256)
        self.onnx = None
        if device == "cpu":
            sys.path.insert(0, str(root / "code"))
            from bambu_onnx import Bambu as BambuOnnx

            self.onnx = BambuOnnx(str(root / "onnx"), threads=threads)
            self.pool = ThreadPoolExecutor(workers)
        self.lock = threading.Lock()  # PyTorch: một lượt mỗi lúc
        self.hop = 0  # mẫu / khung, đo lúc warmup
        self._durs: dict[tuple[int, ...], np.ndarray] = {}  # mảnh → số khung thô từng token (speed 1)

    # ------------------------------------------------------------------ văn bản
    @lru_cache(maxsize=8192)
    def pieces(self, text: str) -> tuple[tuple[int, ...], ...]:
        from may_kokoro.tokens import encode_ids
        from text_tools import split_sentences

        out = []
        for p in split_sentences(text, "vi"):
            ids = encode_ids(p, "vi")
            if ids:
                out.append(tuple(ids))
        return tuple(out)

    # ------------------------------------------------------------------ độ dài
    @torch.no_grad()
    def _raw_durs(self, ids_list: list[tuple[int, ...]]) -> list[np.ndarray]:
        """Số khung (chưa làm tròn, chưa chia speed) của từng token [len(ids)+2] — y như synth_batch tính."""
        from bambu_batch import _lstm, _pick, _up, make_pad_safe

        m, dev = self.tts.m, self.device
        make_pad_safe(m)
        B = len(ids_list)
        L = torch.tensor([len(i) + 2 for i in ids_list], device=dev)
        T = _up(int(L.max()), 16)
        x = torch.zeros(B, T, dtype=torch.long, device=dev)
        for b, ids in enumerate(ids_list):
            x[b, 1 : len(ids) + 1] = torch.tensor(ids, device=dev)
        tm = torch.arange(T, device=dev)[None, :] >= L[:, None]
        with torch.autocast("cuda", dtype=torch.float16, enabled=dev.startswith("cuda")):
            bd = _pick(m, B)("bert", x, attention_mask=(~tm).int())
            d_en = m.bert_encoder(bd).transpose(-1, -2)
            s = self.ref[None, 128:].expand(B, -1)
            d = m.predictor.text_encoder(d_en, s, L, tm)
            dur = torch.sigmoid(m.predictor.duration_proj(_lstm(m.predictor.lstm, d, L, T))).sum(-1)
        dur = dur.float().cpu().numpy()
        return [dur[b, : int(L[b])] for b in range(B)]

    def raw_durs_many(self, ids_list: list[tuple[int, ...]]) -> None:
        """Tính theo lô cho mọi mảnh chưa có trong cache."""
        todo = list(dict.fromkeys(i for i in ids_list if i not in self._durs))
        for k in range(0, len(todo), 32):
            part = todo[k : k + 32]
            with self.lock:
                res = self._raw_durs(part)
            self._durs.update(zip(part, res, strict=True))

    def durs(self, ids: tuple[int, ...]) -> np.ndarray:
        if ids not in self._durs:
            self.raw_durs_many([ids])
        return self._durs[ids]

    def frames(self, ids: tuple[int, ...], speed: float) -> np.ndarray:
        """Số khung từng token [len(ids)+2] khi đọc ở `speed` — làm tròn như model: round(dur / speed), tối thiểu 1."""
        return np.maximum(np.round(self.durs(ids) / speed), 1).astype(np.int64)

    def span(self, ids: tuple[int, ...], pd: np.ndarray) -> tuple[int, int]:
        """(mẫu đầu, mẫu cuối) của phần có lời, theo số khung từng token `pd` [len(ids)+2]."""
        from audio_tools import PAUSES

        ends = np.cumsum(pd) * self.hop
        said = [k for k, t in enumerate((0, *ids, 0)) if t not in PAUSES]
        if not said:
            return 0, int(ends[-1])
        return int(ends[said[0] - 1]), int(ends[said[-1]])

    def seconds(self, pieces, speed: float) -> float:
        """Độ dài (giây) âm thanh trả về khi đọc ở `speed`: phần có lời + EDGE hai đầu, GAP giữa các mảnh."""
        speech = 0
        for p in pieces:
            a, b = self.span(p, self.frames(p, speed))
            speech += b - a
        return speech / SR + 2 * EDGE * len(pieces) + GAP * (len(pieces) - 1)

    def solve_speed(self, pieces, target: float) -> float:
        """speed để đọc vừa `target` giây (chia đôi trên đường đơn điệu giảm theo speed)."""
        lo, hi = MIN_SPEED, MAX_SPEED
        if self.seconds(pieces, lo) <= target:
            return lo
        if self.seconds(pieces, hi) >= target:
            return hi
        for _ in range(30):
            mid = (lo + hi) / 2
            if self.seconds(pieces, mid) > target:
                lo = mid
            else:
                hi = mid
        return hi

    # ------------------------------------------------------------------ sinh âm thanh
    def _gpu_batch(self, jobs: list[tuple[tuple[int, ...], float]]) -> list[tuple[np.ndarray, np.ndarray]]:
        """→ (âm thanh, số khung thực của từng token) mỗi mảnh."""
        from bambu_batch import synth_batch

        out: list = [None] * len(jobs)
        order = sorted(range(len(jobs)), key=lambda k: len(jobs[k][0]))
        for i in range(0, len(order), GPU_BUCKET):
            g = order[i : i + GPU_BUCKET]
            R = self.ref[None].expand(len(g), -1)
            with self.lock:
                res = synth_batch(self.tts.m, self.tts.smp, [list(jobs[k][0]) for k in g], R, fp16=True,
                                  speed=[float(jobs[k][1]) for k in g], return_dur=True)
            for k, (y, pd, _hop) in zip(g, res, strict=True):
                out[k] = (y.numpy(), pd.numpy())
        return out

    def _onnx_one(self, ids: tuple[int, ...], speed: float) -> tuple[np.ndarray, np.ndarray]:
        """như code/bambu_onnx.py Bambu.__call__ nhưng trả cả số khung từng token."""
        from audio_tools import clean_edges

        o = self.onnx
        x = np.array([[0, *ids, 0]], np.int64)
        bd = o.bert.run(None, {"input_ids": x})[0]
        y, *fr = o.syn.run(None, {"input_ids": x, "bd": bd, "style": self.ref_np.astype(o.dt),
                                  "speed": np.array([speed], o.dt)})
        y = y.astype(np.float32).reshape(-1)
        if not fr:  # file ONNX cũ (trước 17/12/2026) không trả số khung → dùng số dự đoán
            return y, self.frames(ids, speed)
        f = fr[0].reshape(-1)[: x.shape[1]].astype(np.int64)
        return clean_edges(y, f, list(ids), int(round(len(y) / f.sum()))), f

    def _cpu_batch(self, jobs: list[tuple[tuple[int, ...], float]]) -> list[tuple[np.ndarray, np.ndarray]]:
        return list(self.pool.map(lambda j: self._onnx_one(j[0], float(j[1])), jobs))

    def render(self, reqs: list[tuple[tuple, float]]) -> list[np.ndarray]:
        """reqs: (các mảnh của một câu, speed) → âm thanh từng câu (ghép mảnh, chèn GAP)."""
        flat = [(p, sp) for pieces, sp in reqs for p in pieces]
        raw = (self._gpu_batch if self.onnx is None else self._cpu_batch)(flat) if flat else []
        wavs = iter(self._trim(y, p, pd) for (p, _), (y, pd) in zip(flat, raw, strict=True))
        gap = np.zeros(int(GAP * SR), np.float32)
        out = []
        for pieces, _ in reqs:
            parts = []
            for k in range(len(pieces)):
                if k:
                    parts.append(gap)
                parts.append(np.asarray(next(wavs), np.float32).reshape(-1))
            out.append(np.concatenate(parts) if parts else np.zeros(0, np.float32))
        return out

    def _trim(self, y: np.ndarray, ids: tuple[int, ...], pd: np.ndarray) -> np.ndarray:
        """Cắt lặng hai đầu theo đúng ranh giới âm vị model vừa sinh (không đoán theo biên độ), chừa EDGE."""
        y = np.asarray(y, np.float32).reshape(-1)
        a, b = self.span(ids, pd)
        e = int(EDGE * SR)
        out = np.zeros(b - a + 2 * e, np.float32)
        lo = max(a - e, 0)
        seg = y[lo : b + e]
        out[e - (a - lo) :][: len(seg)] = seg
        return out

    def warmup(self) -> None:
        p = self.pieces("Xin chào, hôm nay chúng ta sẽ tìm hiểu một chủ đề thú vị.")
        frames = int(sum(self.frames(x, 1.0).sum() for x in p))
        if self.onnx is None:
            from bambu_batch import synth_batch

            with self.lock:
                y, pd, hop = synth_batch(self.tts.m, self.tts.smp, [list(p[0])], self.ref[None], fp16=True,
                                         return_dur=True)[0]
            self.hop = int(hop)
            got = int(pd.sum())
        else:
            y, pd = self._onnx_one(p[0], 1.0)
            got = int(pd.sum())
            self.hop = int(round(len(y) / got))
        print(f"[warmup] dự đoán {frames} khung, model sinh {got} khung · {self.hop} mẫu/khung", flush=True)

def wav_b64(y: np.ndarray) -> str:
    buf = io.BytesIO()
    sf.write(buf, np.clip(y, -1, 1), SR, format="WAV", subtype="PCM_16")
    return base64.b64encode(buf.getvalue()).decode()


def build_app(bb: Bambu, token: str) -> FastAPI:
    app = FastAPI(title="bambu-ytdub")
    voice_id = f"bambu-breeze-{bb.voice}"
    natural: collections.OrderedDict[str, np.ndarray] = collections.OrderedDict()  # audio speed 1, dùng lại cho /tts

    def auth(authorization: str = Header(default="")) -> None:
        if token and authorization != f"Bearer {token}":
            raise HTTPException(401, "sai token")

    @app.get("/health", dependencies=[Depends(auth)])
    def health() -> dict:
        return {"ok": True, "voice_id": voice_id, "sr": SR, "num_step": 0, "engine": "bambu-breeze",
                "gpu": torch.cuda.get_device_name(0) if bb.onnx is None else "cpu (onnx)",
                "voices": sorted(bb.tts.voices)}

    @app.post("/estimate", dependencies=[Depends(auth)])
    def estimate(req: EstReq) -> dict:
        t0 = time.time()
        pcs = []
        for t in req.texts:
            try:
                pcs.append(bb.pieces(t) if t.strip() else ())
            except Exception as e:  # noqa: BLE001 — câu lỗi chuẩn hoá → null, client tự xử
                print(f"[estimate] lỗi đọc {t!r}: {e}", flush=True)
                pcs.append(())
        bb.raw_durs_many([p for ps in pcs for p in ps])
        out = [round(bb.seconds(p, 1.0), 3) if p else None for p in pcs]
        print(f"[estimate] {len(out)} câu trong {time.time() - t0:.2f}s", flush=True)
        return {"durations": out}

    @app.post("/tts", dependencies=[Depends(auth)])
    def tts(req: TTSReq) -> dict:
        t0 = time.time()
        pcs = [bb.pieces(it.text) if it.text.strip() else () for it in req.items]
        bb.raw_durs_many([p for ps in pcs for p in ps])
        speeds = []
        for it, p in zip(req.items, pcs, strict=True):
            if it.duration is not None and p:
                speeds.append(bb.solve_speed(p, max(it.duration, 0.1)))
            else:
                speeds.append(min(max(it.speed or 1.0, MIN_SPEED), MAX_SPEED))
        audios: list[np.ndarray | None] = [None] * len(req.items)
        todo = []
        for i, (it, sp) in enumerate(zip(req.items, speeds, strict=True)):
            if sp == 1.0 and it.text in natural:
                audios[i] = natural[it.text]
            else:
                todo.append(i)
        for i, y in zip(todo, bb.render([(pcs[i], speeds[i]) for i in todo]), strict=True):
            audios[i] = y
            if speeds[i] == 1.0:
                natural[req.items[i].text] = y
                while len(natural) > 512:
                    natural.popitem(last=False)
        secs = sum(len(a) for a in audios) / SR
        detail = " ".join(f"{it.duration or 0:.2f}→{len(a) / SR:.2f}s@{sp:.2f}"
                          for it, a, sp in zip(req.items, audios, speeds, strict=True) if it.duration)
        print(f"[tts] {len(req.items)} câu · {secs:.1f}s audio trong {time.time() - t0:.1f}s  {detail}", flush=True)
        return {"sr": SR, "audios": [wav_b64(a) for a in audios]}

    return app


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--model-dir", default=str(Path.home() / "models" / "bambu-breeze"))
    p.add_argument("--voice", default="vi_nu2_bac", help="id giọng trong voices/voices.json")
    p.add_argument("--token", default="")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8001)
    p.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    p.add_argument("--workers", type=int, default=4, help="CPU: số câu sinh song song")
    p.add_argument("--threads", type=int, default=4, help="CPU: luồng ONNX mỗi câu")
    a = p.parse_args()

    dev = "cuda" if a.device == "cuda" or (a.device == "auto" and torch.cuda.is_available()) else "cpu"
    root = Path(a.model_dir).expanduser().resolve()
    names = {v["id"]: f'{v["name"]} ({v["label"]})' for v in json.loads((root / "voices" / "voices.json").read_text())}
    print(f"[load] {root} trên {dev} · giọng {a.voice} {names.get(a.voice, '')}", flush=True)
    bb = Bambu(root, a.voice, dev, a.workers, a.threads)
    bb.warmup()
    print(f"[ready] http://{a.host}:{a.port}", flush=True)
    uvicorn.run(build_app(bb, a.token), host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
