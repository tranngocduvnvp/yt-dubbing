"""Server nhận giọng nói (Whisper, faster-whisper) cho ytdub: video không có phụ đề (TikTok, Douyin, video tiếng Trung…)
→ nghe ra chữ kèm mốc thời gian từng từ.

    asr/run.sh                      # http://127.0.0.1:8030 (env: PORT, MODEL, ASR_TOKEN, ASR_VENV, IDLE_UNLOAD)

API
- GET  /health → {ok, model, device, loaded}
- POST /transcribe?language=zh|en|…|auto   body = file audio / video bất kỳ (ffmpeg/PyAV đọc được)
  → {language, duration, segments: [{start, end, text, words: [{start, end, word}]}]}

Chỉ dùng thư viện chuẩn + faster-whisper. Model nạp lần đầu được gọi, nhả VRAM sau IDLE_UNLOAD giây không dùng
(mặc định 600) để chừa GPU cho OmniVoice.
"""

from __future__ import annotations

import argparse
import gc
import hmac
import json
import os
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

# câu mồi: Whisper viết tiếng Trung giản thể, có dấu câu (không mồi thì hay ra phồn thể / không dấu)
PROMPTS = {
    "zh": "以下是普通话的句子，使用简体中文，并带有标点符号。",
    "ja": "以下は日本語の文章です。句読点を付けてください。",
}

ARGS: argparse.Namespace
MODEL = None
LOCK = threading.Lock()
LAST_USE = 0.0


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


def get_model():
    global MODEL
    if MODEL is None:
        from faster_whisper import WhisperModel

        t0 = time.time()
        log(f"nạp model {ARGS.model} ({ARGS.device}, {ARGS.compute_type})…")
        MODEL = WhisperModel(ARGS.model, device=ARGS.device, compute_type=ARGS.compute_type)
        log(f"nạp xong sau {time.time() - t0:.1f}s")
    return MODEL


def unloader() -> None:
    global MODEL
    while True:
        time.sleep(30)
        if MODEL is not None and ARGS.idle_unload and time.time() - LAST_USE > ARGS.idle_unload:
            with LOCK:
                if MODEL is not None and time.time() - LAST_USE > ARGS.idle_unload:
                    MODEL = None
                    gc.collect()
                    log("nhả model (lâu không dùng)")


def transcribe(path: str, language: str | None, vad: bool = True) -> dict:
    global LAST_USE
    with LOCK:
        model = get_model()
        t0 = time.time()
        segs, info = model.transcribe(
            path,
            language=language,
            task="transcribe",
            beam_size=ARGS.beam_size,
            vad_filter=vad,  # tắt khi lời nói chìm trong nhạc nền (VAD coi cả đoạn là nhạc → bỏ hết)
            vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 200},
            word_timestamps=True,
            condition_on_previous_text=False,  # tránh vòng lặp lặp câu ở video dài
            initial_prompt=PROMPTS.get(language or ""),
        )
        out = []
        for s in segs:
            words = [{"start": round(w.start, 3), "end": round(w.end, 3), "word": w.word} for w in (s.words or [])]
            out.append({"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip(), "words": words})
        LAST_USE = time.time()
    log(f"{info.language} · {info.duration:.0f}s audio · {len(out)} đoạn · {time.time() - t0:.1f}s")
    return {"language": info.language, "duration": info.duration, "segments": out}


class Handler(BaseHTTPRequestHandler):
    def _json(self, code: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self) -> bool:
        if not ARGS.token:
            return True
        if hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {ARGS.token}"):
            return True
        self._json(401, {"error": "token"})
        return False

    def log_message(self, *_):  # tắt log mỗi request
        pass

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            if self._auth():
                self._json(200, {"ok": True, "model": ARGS.model, "device": ARGS.device, "loaded": MODEL is not None,
                                 "jobs": True})
            return
        if u.path.startswith("/jobs/"):
            if not self._auth():
                return
            j = JOBS.get(u.path[6:])
            if j is None:
                return self._json(404, {"error": "job"})
            return self._json(200, {k: v for k, v in j.items() if k != "t"})
        self._json(404, {"error": "not found"})

    def _read_body(self) -> str | None:
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= 2 * 1024**3:
            self._json(400, {"error": "body"})
            return None
        fd, path = tempfile.mkstemp(suffix=".audio")
        with os.fdopen(fd, "wb") as f:
            left = n
            while left:
                chunk = self.rfile.read(min(left, 1 << 20))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        return path

    def do_POST(self):
        u = urlparse(self.path)
        if u.path not in ("/transcribe", "/jobs"):
            return self._json(404, {"error": "not found"})
        if ARGS.token and not hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {ARGS.token}"):
            # đọc bỏ phần thân trước khi trả 401: đóng kết nối giữa lúc đang gửi file → Cloudflare báo 502 thay vì 401
            left = min(int(self.headers.get("Content-Length") or 0), 64 * 1024**2)
            while left > 0:
                got = self.rfile.read(min(left, 1 << 20))
                if not got:
                    break
                left -= len(got)
            return self._json(401, {"error": "token"})
        q = parse_qs(u.query)
        lang = (q.get("language") or ["auto"])[0]
        lang = None if lang in ("", "auto") else lang
        vad = (q.get("vad") or ["1"])[0] not in ("0", "false", "no")
        path = self._read_body()
        if path is None:
            return
        if u.path == "/jobs":
            # qua Cloudflare Tunnel: request > 100 s bị cắt (lỗi 524) → nhận file, trả mã việc ngay, client hỏi lại
            jid = uuid.uuid4().hex[:12]
            JOBS[jid] = {"state": "running", "t": time.time()}
            threading.Thread(target=run_job, args=(jid, path, lang, vad), daemon=True).start()
            return self._json(200, {"id": jid})
        try:
            self._json(200, transcribe(path, lang, vad))
        except Exception as e:  # noqa: BLE001
            log(f"lỗi: {type(e).__name__}: {e}")
            self._json(500, {"error": f"{type(e).__name__}: {e}"[:400]})
        finally:
            os.unlink(path)


JOBS: dict[str, dict] = {}


def run_job(jid: str, path: str, lang: str | None, vad: bool) -> None:
    try:
        JOBS[jid] = {"state": "done", "result": transcribe(path, lang, vad), "t": time.time()}
    except Exception as e:  # noqa: BLE001
        log(f"lỗi: {type(e).__name__}: {e}")
        JOBS[jid] = {"state": "error", "error": f"{type(e).__name__}: {e}"[:400], "t": time.time()}
    finally:
        os.unlink(path)
        for k in [k for k, v in JOBS.items() if time.time() - v["t"] > 3600]:  # dọn việc cũ hơn 1 giờ
            JOBS.pop(k, None)


def main() -> None:
    global ARGS
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8030)
    p.add_argument("--model", default="large-v3-turbo")
    p.add_argument("--device", default="cuda")
    p.add_argument("--compute-type", default="float16")
    p.add_argument("--beam-size", type=int, default=5)
    p.add_argument("--idle-unload", type=float, default=600)
    p.add_argument("--token", default=os.getenv("ASR_TOKEN", ""))
    ARGS = p.parse_args()
    if ARGS.host not in ("127.0.0.1", "localhost", "::1") and len(ARGS.token) < 16:
        sys.exit("Mở ra ngoài máy (--host) thì phải đặt ASR_TOKEN (≥ 16 ký tự)")
    threading.Thread(target=unloader, daemon=True).start()
    log(f"ytdub ASR · http://{ARGS.host}:{ARGS.port} · {ARGS.model}")
    ThreadingHTTPServer((ARGS.host, ARGS.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
