"""Thuyết minh trực tiếp khi xem trên youtube.com: server cục bộ cho extension Chrome (`ytdub serve`).

Phụ đề YouTube có sẵn cho cả video ngay từ đầu → không cần nghe trực tiếp, chỉ cần dịch + sinh giọng ĐI TRƯỚC chỗ
đang xem. Video được chia cửa sổ ~25 s (cắt ở chỗ hết câu / ngừng lâu); worker xử lý cửa sổ chứa chỗ đang xem trước,
rồi lần lượt các cửa sổ phía sau trong tầm `--lookahead` giây (mặc định 5 phút, kể cả lúc pause; 0 = hết video). Extension hỏi /api/state mỗi ~1.5 s (kèm chỗ đang xem),
tải audio từng câu qua /api/audio và tự phát đúng mốc theo video.currentTime.

Lưu đĩa ở work/<id>/live/: phụ đề gốc (captions.json) + từng cửa sổ đã xong (câu dịch + wav từng câu). Xem lại video
→ mọi cửa sổ đã lưu có ngay, không gọi yt-dlp / LLM / OmniVoice. Khoá cửa sổ = hash(nội dung phụ đề, giọng, sps,
max-rate) → đổi giọng hoặc tham số thì làm lại. Cửa sổ phải tạm dùng edge-tts (Colab rớt) không lưu.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import subprocess
import os
import time
import wave
from dataclasses import dataclass, field, replace
from pathlib import Path

import aiohttp
import numpy as np
from aiohttp import web

from . import audio, bilingual, subs
from .models import Chunk, Segment, Word
from .omnivoice import OmniVoiceError
from .pipeline import Options, compute_slots, fit_segments, fit_segments_omni, log
from .segment import SENT_END, chunk_words, compute_chunk_slots
from .translate import Translator

CLIENT_CAPTIONS_WAIT = 20.0  # chờ extension gửi phụ đề (lấy trong Chrome) tối đa bao lâu rồi mới tự dùng yt-dlp
AWAY_STOP = 120.0  # extension không hỏi quá 2 phút (đóng tab) → thôi làm trước, đỡ tốn LLM / GPU
IDLE_DROP = 15 * 60  # bỏ video khỏi bộ nhớ sau 15 phút không ai hỏi


def make_windows(
    chunks: list[Chunk], ends: set[int] | None = None, target: float = 25.0, lo: float = 15.0, hi: float = 35.0
) -> list[list[Chunk]]:
    """Chia chunk thành cửa sổ ~target giây, CHỈ cắt ở chỗ hết câu (`ends`: id chunk cuối câu, do LLM đánh dấu) để
    không câu nào bị xé đôi giữa hai cửa sổ (mỗi cửa sổ dịch riêng). Không có `ends` → đoán theo dấu câu / chỗ ngừng.
    Cửa sổ đầu ngắn bằng nửa (~12 s) để xem từ đầu video chờ warmup ít hơn."""
    if ends is None:
        ends = {c.id for c in chunks if SENT_END.search(c.text)}
    out: list[list[Chunk]] = []
    i = 0
    while i < len(chunks):
        scale = 0.5 if not out else 1.0
        tg, lo_, hi_ = target * scale, lo * scale, hi * scale
        t0 = chunks[i].start
        if chunks[-1].start - t0 <= hi_:
            out.append(chunks[i:])
            break
        in_range = [k for k in range(i + 1, len(chunks)) if lo_ <= chunks[k].start - t0 <= hi_]
        cands = [k for k in in_range if chunks[k - 1].id in ends]
        if not cands:  # câu dài vắt qua cả khoảng [lo, hi] → cắt ở chỗ hết câu gần nhất sau lo (cửa sổ dài hơn)
            cands = [next((k for k in range(i + 1, len(chunks)) if chunks[k - 1].id in ends
                           and chunks[k].start - t0 > lo_), 0)]
        if not cands[0]:  # không còn chỗ hết câu nào (hiếm) → khoảng ngừng dài nhất
            cands = in_range or [next(k for k in range(i + 1, len(chunks)) if chunks[k].start - t0 > lo_)]
        cut = max(cands, key=lambda k: (chunks[k].start - chunks[k - 1].end, -abs(chunks[k].start - t0 - tg)))
        out.append(chunks[i:cut])
        i = cut
    return out


def wav_bytes(x: np.ndarray, sr: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())
    return buf.getvalue()


@dataclass
class Window:
    idx: int
    chunks: list[Chunk]
    start: float  # mốc chunk đầu
    end: float  # mốc bắt đầu cửa sổ sau (hoặc hết video)
    state: str = "pending"  # pending | running | done | error
    error: str = ""
    segs: list[Segment] = field(default_factory=list)


class LiveVideo:
    def __init__(self, vid: str, translator: Translator, o: Options, workdir: Path, lookahead: float = 300.0):
        self.vid = vid
        self.lookahead = lookahead  # làm trước tối đa bao nhiêu giây so với chỗ đang xem; 0 = tới hết video
        self.translator = translator
        self.o = o
        self.workdir = workdir
        self.cache = workdir / "live"
        # need_captions: chờ extension gửi phụ đề lấy trong Chrome (IP + phiên YouTube của người xem) — server
        # đặt trên VPS gọi YouTube bằng yt-dlp hay bị chặn "not a bot"
        self.status = "loading" if (self.cache / "captions.json").exists() else "need_captions"
        self.client_caps: dict | None = None  # phụ đề / lỗi extension gửi lên
        self.caps_event = asyncio.Event()
        self.error = ""
        self.note = ""  # vd "OmniVoice không gọi được → tạm dùng edge-tts"
        self.title = ""
        self.total: float | None = None
        self.windows: list[Window] = []
        self.ends: set[int] = set()  # id chunk kết thúc câu
        self.audio: dict[str, Path] = {}  # id câu → file wav
        self.playhead = 0.0
        self.last_seen = time.time()
        self.wake = asyncio.Event()
        self.task = asyncio.create_task(self._run())

    def touch(self, t: float | None) -> None:
        self.last_seen = time.time()
        if t is not None and abs(t - self.playhead) > 0.5:
            self.playhead = t
            self.wake.set()

    async def _captions(self) -> tuple[list[Word], str, str]:
        f = self.cache / "captions.json"
        if f.exists():
            c = json.loads(f.read_text("utf-8"))
        else:
            c = await self._client_captions()
            if c is None:  # extension không gửi được → tự lấy bằng yt-dlp (chạy ở máy nhà thì được)
                self.status = "loading"
                try:
                    c = await self._ytdlp_captions()
                except Exception as e:
                    why = (self.client_caps or {}).get("error") or "extension không gửi phụ đề"
                    raise RuntimeError(f"Không lấy được phụ đề — trình duyệt: {why}; yt-dlp: {_short(e)}") from e
            self.cache.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(c, ensure_ascii=False), "utf-8")
        self.title = c["title"]
        self.total = float(c["duration"] or 0) or None
        return subs.parse_json3(c["json3"]), c["kind"], c["lang"]

    def put_captions(self, data: dict) -> None:
        """Extension gửi phụ đề lấy trong Chrome ({title, duration, kind, lang, json3}) hoặc {error}."""
        self.client_caps = data
        self.caps_event.set()

    async def _client_captions(self) -> dict | None:
        try:
            await asyncio.wait_for(self.caps_event.wait(), CLIENT_CAPTIONS_WAIT)
        except asyncio.TimeoutError:
            return None
        c = self.client_caps or {}
        if c.get("error") or not isinstance(c.get("json3"), dict) or not subs.parse_json3(c["json3"]):
            return None
        log(f"[live] {self.vid} phụ đề do extension gửi ({c.get('kind')}, {c.get('lang')})")
        return {k: c.get(k) for k in ("title", "duration", "kind", "lang", "json3")}

    async def _ytdlp_captions(self) -> dict:
        info = await asyncio.to_thread(subs.extract_info, f"https://www.youtube.com/watch?v={self.vid}")
        track_url, kind, lang = subs.pick_track(info)
        return {
            "title": info.get("title") or "",
            "duration": info.get("duration") or 0,
            "kind": kind,
            "lang": lang,
            "json3": await asyncio.to_thread(subs.download_json3, track_url),
        }

    async def _load(self) -> None:
        words, kind, lang = await self._captions()
        chunks = chunk_words(words)
        compute_chunk_slots(chunks)
        if not chunks:
            raise RuntimeError("Video không có phụ đề tiếng Anh")
        self.ends = await self.translator.sentence_ends(chunks, self.title)
        groups = make_windows(chunks, self.ends)
        for k, cs in enumerate(groups):
            end = groups[k + 1][0].start if k + 1 < len(groups) else (self.total or cs[-1].end + 2.0)
            self.windows.append(Window(k, cs, cs[0].start, end))
        saved = [w for w in self.windows if self._restore(w)]
        log(f"[live] {self.vid} {self.title!r} · phụ đề {kind} ({lang}) · {len(chunks)} mẩu → {len(groups)} cửa sổ"
            f" · {len(saved)} cửa sổ đã lưu từ lần trước")

    def _key(self, w: Window) -> str:
        o = self.o
        # giọng OmniVoice chọn trên Colab, không biết được khi Colab tắt → khoá chung "omnivoice"
        voice = "omnivoice" if o.tts == "omnivoice" else o.voice
        raw = json.dumps(["v3", voice, o.sps, o.max_rate, o.max_slow, round(w.end, 2),  # v3: lấp thời lượng câu
                          [(c.start, c.end, c.text) for c in w.chunks]])
        return f"w{w.idx:03d}_" + hashlib.sha1(raw.encode()).hexdigest()[:12]

    def _restore(self, w: Window) -> bool:
        d = self.cache / self._key(w)
        meta = d / "segs.json"
        if not meta.exists():
            return False
        segs = []
        for j in json.loads(meta.read_text("utf-8")):
            s = Segment(id=j["id"], start=j["start"], end=j["end"], en=j["en"], vi=j["vi"], slot=j["slot"],
                        rate=j["rate"], dur=j["dur"])
            if (d / f"{s.id}.wav").exists():
                self.audio[str(s.id)] = d / f"{s.id}.wav"
            segs.append(s)
        self._place(w, segs)
        w.segs, w.state = segs, "done"
        return True

    def _place(self, w: Window, segs: list[Segment]) -> None:
        prev = self.windows[w.idx - 1] if w.idx else None
        cursor = prev.segs[-1].placed_at + prev.segs[-1].dur + self.o.gap if prev and prev.segs else 0.0
        for s in segs:
            s.placed_at = max(s.start, cursor)  # câu trước chưa nói xong → lùi lại (trôi), như bản offline
            cursor = s.placed_at + s.dur + self.o.gap

    def _next_window(self) -> Window | None:
        if time.time() - self.last_seen > AWAY_STOP:
            return None
        t = self.playhead
        ahead = self.lookahead or float("inf")
        todo = [w for w in self.windows if w.state == "pending" and w.end > t - 1 and w.start < t + ahead]
        return min(todo, key=lambda w: w.start) if todo else None  # gần chỗ đang xem nhất trước

    async def _run(self) -> None:
        try:
            await self._load()
            self.status = "ready"
        except Exception as e:
            self.status, self.error = "error", _short(e)
            log(f"[live] {self.vid} lỗi: {self.error}")
            return
        # 2 worker: dịch (LLM) cửa sổ sau chạy chồng lúc sinh giọng cửa sổ trước → đi trước chỗ đang xem xa hơn
        await asyncio.gather(self._worker(), self._worker())

    async def _worker(self) -> None:
        while time.time() - self.last_seen < IDLE_DROP:
            w = self._next_window()
            if w is None:
                self.wake.clear()
                try:
                    await asyncio.wait_for(self.wake.wait(), 2.0)
                except asyncio.TimeoutError:
                    pass
                continue
            await self._process(w)

    async def _process(self, w: Window) -> None:
        w.state = "running"
        t0 = time.time()
        try:
            prev_txt = [c.text for c in self.windows[w.idx - 1].chunks[-3:]] if w.idx else []
            segs = await self.translator.translate_chunks(
                w.chunks, self.o.sps, self.title, ends=self.ends, context=[" ".join(prev_txt)] if prev_txt else None
            )
            compute_slots(segs, w.end)
            tts_dir = self.workdir / "tts_cache"
            fallback = False
            if self.o.tts == "omnivoice":
                try:
                    await fit_segments_omni(segs, self.translator, self.o, tts_dir)
                    self.note = ""
                except (OmniVoiceError, aiohttp.ClientError, asyncio.TimeoutError) as e:
                    # Colab ngắt giữa chừng → vẫn có tiếng, đỡ hơn im lặng
                    self.note = f"{str(e) or type(e).__name__} → tạm dùng edge-tts"
                    log(f"[live] {self.note}")
                    fallback = True
                    await fit_segments(segs, self.translator, replace(self.o, tts="edge"), tts_dir)
            else:
                await fit_segments(segs, self.translator, self.o, tts_dir)
            d = self.cache / self._key(w)
            d.mkdir(parents=True, exist_ok=True)
            for i, s in enumerate(segs):
                s.id = w.idx * 1000 + i
                if s.audio is not None and len(s.audio):
                    (d / f"{s.id}.wav").write_bytes(wav_bytes(s.audio, self.o.sr))
                    self.audio[str(s.id)] = d / f"{s.id}.wav"
                s.audio = None
            if not fallback:  # ghi segs.json sau cùng = đánh dấu cửa sổ lưu trọn
                (d / "segs.json").write_text(json.dumps([s.to_json() for s in segs], ensure_ascii=False), "utf-8")
            self._place(w, segs)
            w.segs, w.state = segs, "done"
            log(f"[live] {self.vid} cửa sổ {w.idx + 1}/{len(self.windows)} ({w.start:.0f}–{w.end:.0f}s,"
                f" {len(segs)} câu) xong sau {time.time() - t0:.1f}s · đang xem {self.playhead:.0f}s")
        except Exception as e:
            w.state, w.error = "error", _short(e)
            log(f"[live] {self.vid} cửa sổ {w.idx} lỗi: {w.error}")

    def state(self) -> dict:
        segs = [s for w in self.windows for s in w.segs]
        shows = bilingual.timings(segs, self.total) if segs else []
        return {
            "status": self.status,
            "error": self.error,
            "note": self.note,
            "title": self.title,
            "tts": self.o.tts,
            "windows": [{"start": w.start, "end": w.end, "state": w.state, "error": w.error} for w in self.windows],
            "segments": [
                {
                    "id": str(s.id),
                    "start": round(s.start, 3),
                    "at": round(s.placed_at, 3),
                    "dur": round(s.dur, 3),
                    "show": [round(a, 3), round(b, 3)],
                    "vi": s.vi,
                    "en": s.en,
                    "audio": str(s.id) in self.audio,
                }
                for s, (a, b) in zip(segs, shows, strict=True)
            ],
        }


def stretched(path: Path, rate: float) -> Path:
    """Bản kéo dãn tốc độ `rate` (giữ cao độ, ffmpeg atempo) của một câu, cache cạnh file gốc. Extension phát giọng
    bằng Web Audio (không có preservesPitch) nên đổi tốc độ giọng / tốc độ video làm ở đây."""
    out = path.with_name(f"{path.stem}@{rate:.2f}.wav")
    if not out.exists():
        chain, r = [], rate
        while r > 2.0:  # atempo nhận 0.5–2 mỗi tầng
            chain.append("atempo=2.0")
            r /= 2.0
        while r < 0.5:
            chain.append("atempo=0.5")
            r /= 0.5
        chain.append(f"atempo={r:.4f}")
        tmp = out.with_suffix(".tmp.wav")
        subprocess.run([audio.ffmpeg_exe(), "-y", "-v", "error", "-i", str(path), "-filter:a", ",".join(chain),
                        str(tmp)], check=True)
        tmp.replace(out)
    return out


def _short(e: Exception) -> str:
    return f"{type(e).__name__}: {e}"[:300]


ADMIN_HEADER = "X-Ytdub-Admin"  # ứng dụng desktop (ytdub-app): khoá ngẫu nhiên mỗi lần mở, chỉ cửa sổ app biết


@dataclass
class Runtime:
    """Cấu hình đang chạy của server — ứng dụng desktop đổi được lúc chạy (`app["reconfigure"]`)."""

    translator: Translator | None
    o: Options
    token: str = ""
    lookahead: float = 300.0
    usd_vnd: float = 26000


RUNTIME = web.AppKey("runtime", Runtime)
VIDEOS = web.AppKey("videos", dict)
RECONFIGURE = web.AppKey("reconfigure", object)


def make_app(
    translator: Translator | None,
    o: Options,
    workroot: Path,
    usd_vnd: float = 26000,
    token: str = "",
    lookahead: float = 300.0,
    admin_secret: str = "",
) -> web.Application:
    videos: dict[str, LiveVideo] = {}
    rt = Runtime(translator, o, token, lookahead, usd_vnd)

    def is_admin(request: web.Request) -> bool:
        return bool(admin_secret) and request.remote in ("127.0.0.1", "::1") and hmac.compare_digest(
            request.headers.get(ADMIN_HEADER, ""), admin_secret)

    @web.middleware
    async def guard(request: web.Request, handler):
        path = request.path
        if path == "/app" or path.startswith("/app/"):  # giao diện tĩnh của ứng dụng desktop, không chứa bí mật
            return await handler(request)
        if path.startswith("/api/admin/"):
            if not is_admin(request):
                raise web.HTTPForbidden(text="admin")
            return await handler(request)
        if is_admin(request):
            return await handler(request)
        # chỉ extension (Origin chrome-extension://) hoặc công cụ cục bộ (không Origin) — trang web lạ không gọi được
        origin = request.headers.get("Origin", "")
        if origin and not origin.startswith("chrome-extension://"):
            raise web.HTTPForbidden(text="origin")
        # server mở ra internet (VPS) → bắt buộc token, không thì ai biết URL cũng tiêu tiền API dịch của mình
        if rt.token and not hmac.compare_digest(request.headers.get("Authorization", ""), f"Bearer {rt.token}"):
            raise web.HTTPUnauthorized(text="token")
        return await handler(request)

    def get(vid: str) -> LiveVideo:
        if not vid or len(vid) > 20 or not vid.replace("-", "").replace("_", "").isalnum():
            raise web.HTTPBadRequest(text="video id")
        for k in [k for k, v in videos.items() if time.time() - v.last_seen > IDLE_DROP]:
            videos.pop(k).task.cancel()
        if vid not in videos:
            if rt.translator is None:
                raise web.HTTPServiceUnavailable(text="Chưa cấu hình API key Qwen — mở ứng dụng ytdub → Cài đặt")
            videos[vid] = LiveVideo(vid, rt.translator, rt.o, workroot / vid, rt.lookahead)
        return videos[vid]

    def reconfigure(translator: Translator | None, o: Options, token: str = "", lookahead: float = 300.0,
                    usd_vnd: float = 26000) -> None:
        """Đổi cấu hình lúc đang chạy: bỏ các video đang làm dở (lần hỏi sau extension tạo lại theo cấu hình mới,
        cửa sổ đã lưu đĩa vẫn dùng lại nếu khoá trùng)."""
        rt.translator, rt.o, rt.token, rt.lookahead, rt.usd_vnd = translator, o, token, lookahead, usd_vnd
        for v in videos.values():
            v.task.cancel()
        videos.clear()

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"ok": True, "tts": rt.o.tts, "configured": rt.translator is not None})

    async def usage(request: web.Request) -> web.Response:
        log_ = rt.translator.usage_log if rt.translator else None
        if log_ is None:
            raise web.HTTPNotFound(text="usage")
        days = max(1, min(int(request.query.get("days", "7")), 90))
        data = await asyncio.to_thread(log_.summary, days)
        return web.json_response({**data, "usd_vnd": rt.usd_vnd})

    async def state(request: web.Request) -> web.Response:
        v = get(request.query.get("v", ""))
        t = request.query.get("t")
        v.touch(float(t) if t else None)
        return web.json_response(v.state())

    async def captions(request: web.Request) -> web.Response:
        v = get(request.query.get("v", ""))
        try:
            data = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise web.HTTPBadRequest(text="json") from None
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text="json")
        v.put_captions(data)
        return web.json_response({"ok": True})

    async def audio(request: web.Request) -> web.Response:
        v = get(request.query.get("v", ""))
        f = v.audio.get(request.query.get("id", ""))
        if f is None or not f.exists():
            raise web.HTTPNotFound()
        try:
            rate = min(4.0, max(0.25, float(request.query.get("rate") or 1)))
        except ValueError:
            raise web.HTTPBadRequest(text="rate") from None
        if abs(rate - 1) > 0.005:
            f = await asyncio.to_thread(stretched, f, rate)
        return web.Response(body=f.read_bytes(), content_type="audio/wav")

    app = web.Application(middlewares=[guard], client_max_size=32 * 1024**2)  # phụ đề video dài vài MB
    app[RUNTIME], app[VIDEOS], app[RECONFIGURE] = rt, videos, reconfigure
    app.router.add_get("/api/health", health)
    app.router.add_get("/api/usage", usage)
    app.router.add_get("/api/state", state)
    app.router.add_get("/api/audio", audio)
    app.router.add_post("/api/captions", captions)
    return app


def serve(
    translator: Translator,
    o: Options,
    host: str = "127.0.0.1",
    port: int = 8777,
    token: str = "",
    lookahead: float = 300.0,
) -> None:
    log(f"[live] ytdub serve ở http://{host}:{port} · giọng {o.tts} · {'có' if token else 'không'} token"
        " · mở YouTube trên Chrome (đã cài extension)")
    usd_vnd = float(os.getenv("USD_VND", "26000"))  # tỉ giá để popup quy ra tiền Việt
    app = make_app(translator, o, Path("work"), usd_vnd, token, lookahead)
    web.run_app(app, host=host, port=port, print=None)
