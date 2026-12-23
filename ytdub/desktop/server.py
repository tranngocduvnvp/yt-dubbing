"""API cho giao diện ứng dụng desktop, gắn thêm vào server `ytdub serve` (live.make_app).

Mọi đường /api/admin/* chỉ nhận request từ chính máy này kèm header X-Ytdub-Admin = khoá ngẫu nhiên tạo mỗi lần mở
ứng dụng (live.make_app kiểm). Extension và trang web lạ không gọi được.
"""

from __future__ import annotations

import asyncio
import collections
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import aiohttp
from aiohttp import web
from openai import AsyncOpenAI

from .. import __version__, asr, bilingual, douyin, llm_proxy, providers, subs, tiktok
from ..translate import Translator, parse_json
from ..live import RECONFIGURE, RUNTIME, VIDEOS, make_app
from ..pipeline import omni_voice_sps
from . import config as cfgmod
from . import jobs as jobmod
from . import runtimes
from . import library, localvid

UI_DIR = Path(__file__).parent / "ui"
FONTS_DIR = Path(__file__).parent.parent / "fonts"


def resource_dir() -> Path:
    """Thư mục tài nguyên đi kèm: bản đóng gói PyInstaller giải nén vào sys._MEIPASS, bản chạy từ repo là gốc repo."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))


class LogBuffer:
    """Thay sys.stderr: vẫn in ra terminal (nếu có) + giữ ~800 dòng cuối cho tab Nhật ký."""

    def __init__(self, orig, size: int = 800):
        self.orig = orig
        self.lines: collections.deque[tuple[int, float, str]] = collections.deque(maxlen=size)
        self.seq = 0
        self._part = ""
        self._lock = threading.Lock()

    def write(self, s: str) -> int:
        if self.orig is not None:
            try:
                self.orig.write(s)
            except Exception:
                pass
        with self._lock:
            self._part += s
            *done, self._part = self._part.split("\n")
            for line in done:
                if line.strip():
                    self.seq += 1
                    self.lines.append((self.seq, time.time(), line))
        return len(s)

    def flush(self) -> None:
        if self.orig is not None:
            try:
                self.orig.flush()
            except Exception:
                pass

    def isatty(self) -> bool:
        return False

    def since(self, n: int) -> list[dict]:
        with self._lock:
            return [{"n": k, "t": t, "line": line} for k, t, line in self.lines if k > n]


def _clean_env() -> dict:
    """Bản đóng gói PyInstaller (Linux) đặt LD_LIBRARY_PATH vào thư viện kèm theo → xdg-open / trình duyệt mở từ app
    sẽ nạp nhầm thư viện. Trả lại môi trường gốc cho tiến trình con."""
    env = dict(os.environ)
    if "LD_LIBRARY_PATH_ORIG" in env:
        env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    elif getattr(sys, "frozen", False):
        env.pop("LD_LIBRARY_PATH", None)
    return env


def open_external(target: str) -> None:
    """Mở thư mục / file / URL bằng chương trình mặc định của hệ điều hành."""
    if sys.platform == "win32":
        os.startfile(target)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target], env=_clean_env())
    else:
        env = _clean_env()
        # Ưu tiên XDG portal: dịch vụ của phiên đăng nhập mở link bằng trình duyệt mặc định, nên vẫn chạy được khi app bị
        # khởi động trong môi trường hạn chế (NoNewPrivs/sandbox) — ở đó Chrome do xdg-open gọi sẽ tự thoát mà xdg-open
        # vẫn báo thành công.
        if "://" in target and shutil.which("gdbus"):
            try:
                r = subprocess.run(
                    ["gdbus", "call", "--session", "--dest", "org.freedesktop.portal.Desktop",
                     "--object-path", "/org/freedesktop/portal/desktop",
                     "--method", "org.freedesktop.portal.OpenURI.OpenURI", "", target, "{}"],
                    env=env, capture_output=True, text=True, timeout=10,
                )
                if r.returncode == 0:
                    return
                print(f"[app] portal OpenURI lỗi: {r.stderr.strip()}", file=sys.stderr)
            except (OSError, subprocess.TimeoutExpired) as e:
                print(f"[app] portal OpenURI lỗi: {e}", file=sys.stderr)
        subprocess.Popen(["xdg-open", target], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def install_extension(data: Path) -> Path:
    """Chép extension Chrome đi kèm ra thư mục dữ liệu (bản đóng gói giải nén vào thư mục tạm, xoá khi tắt app — Chrome
    cần một thư mục cố định cho *Load unpacked*)."""
    src = resource_dir() / "extension"
    dst = data / "extension"
    if src.is_dir() and src.resolve() != dst.resolve():
        try:
            shutil.copytree(src, dst, dirs_exist_ok=True)
        except OSError as e:
            print(f"[app] không chép được extension ra {dst}: {e}", file=sys.stderr)
    return dst if dst.is_dir() else src


class Desktop:
    def __init__(self, cfg: cfgmod.AppConfig, first_run: bool, secret: str, logs: LogBuffer | None = None):
        self.cfg = cfg
        self.first_run = first_run
        self.secret = secret
        self.logs = logs
        self.data = cfg.data_path
        self.work = self.data / "work"
        self.out = self.data / "out"
        self.extension_dir = install_extension(self.data)
        self.port = cfg.port
        self.port_conflict = False
        self.started = time.time()
        self.apply_state = {"state": "starting", "message": ""}  # starting | measuring | ready | error
        self.restart_required = False
        self.app = make_app(None, cfg.options(), self.work, cfg.usd_vnd, "", cfg.lookahead, admin_secret=secret)
        self.probe_cache: dict[str, dict] = {}  # id → info yt-dlp (dịch offline dùng lại, khỏi hỏi YouTube lần 2)
        self.sessions: dict[str, tuple] = {}  # id → (info thô, phiên yt-dlp) của TikTok / Douyin… để tải video
        self.jobs = jobmod.JobManager(self)
        # LLM chạy trên máy (Ollama) gọi qua /llm/v1: tắt chế độ suy nghĩ, ép JSON — xem ytdub/llm_proxy.py
        self.app.add_subapp("/llm/", llm_proxy.embedded(cfg.model if cfg.provider == "local" else "qwen3.5:9b"))
        self.servers = runtimes.Manager(self)
        self._routes()
        self._apply_task: asyncio.Task | None = None

    def runtime(self):
        return self.app[RUNTIME]

    # ---------- áp cấu hình vào server đang chạy ----------
    async def apply(self) -> None:
        c = self.cfg
        o = c.options()
        warn = ""
        if c.tts == "omnivoice" and not c.omni_url:
            o.tts, warn = "edge", "Chưa có địa chỉ OmniVoice → tạm dùng giọng edge-tts"
        if o.tts == "omnivoice" and not c.sps:
            self.apply_state = {"state": "measuring", "message": "Đang đo tốc độ đọc của giọng OmniVoice…"}
            try:
                o.sps = await asyncio.wait_for(omni_voice_sps(o, self.data / ".cache/voice_sps.json"), 60)
                print(f"[tts] giọng OmniVoice đọc {o.sps} âm tiết/giây", file=sys.stderr)
            except Exception as e:
                o.sps = 4.0
                warn = f"Chưa đo được tốc độ giọng OmniVoice ({str(e)[:140] or type(e).__name__}) → dùng 4.0 âm tiết/giây"
                print(f"[tts] {warn}", file=sys.stderr)
        tr = c.translator()
        self.app[RECONFIGURE](tr, o, "", c.lookahead, c.usd_vnd)
        if tr is None:
            self.apply_state = {"state": "error", "message": "Chưa cấu hình mô hình dịch (API key / model) — vào Cài đặt"}
        else:
            self.apply_state = {"state": "ready", "message": warn}

    def schedule_apply(self) -> None:
        if self._apply_task and not self._apply_task.done():
            self._apply_task.cancel()
        self._apply_task = asyncio.ensure_future(self.apply())

    # ---------- routes ----------
    def _routes(self) -> None:
        r = self.app.router
        r.add_get("/app", self.to_index)
        r.add_get("/app/", self.index)
        r.add_static("/app/fonts/", FONTS_DIR)
        r.add_static("/app/static/", UI_DIR)
        r.add_get("/api/admin/bootstrap", self.bootstrap)
        r.add_post("/api/admin/config", self.save_config)
        r.add_post("/api/admin/test-llm", self.test_llm)
        r.add_post("/api/admin/models", self.list_models)
        r.add_post("/api/admin/test-omni", self.test_omni)
        r.add_get("/api/admin/status", self.status)
        r.add_get("/api/admin/library", self.library)
        r.add_get("/api/admin/library/{vid}", self.video)
        r.add_get("/api/admin/library/{vid}/export", self.export)
        r.add_delete("/api/admin/library/{vid}", self.delete)
        r.add_post("/api/admin/open", self.open)
        r.add_get("/api/admin/logs", self.get_logs)
        r.add_post("/api/admin/probe", self.probe)
        r.add_post("/api/admin/preview", self.preview)
        r.add_post("/api/admin/test-asr", self.test_asr)
        r.add_get("/api/admin/servers", self.servers_state)
        r.add_post("/api/admin/servers/{kind}/{action}", self.servers_action)
        r.add_get("/api/admin/jobs", self.list_jobs)
        r.add_post("/api/admin/jobs", self.new_job)
        r.add_post("/api/admin/jobs/{jid}/cancel", self.cancel_job)
        r.add_post("/api/admin/jobs/{jid}/retry", self.retry_job)
        r.add_delete("/api/admin/jobs/{jid}", self.remove_job)

    async def to_index(self, _: web.Request) -> web.Response:
        raise web.HTTPFound("/app/")

    async def index(self, _: web.Request) -> web.Response:
        # gắn ?v=<thời gian sửa file> vào css/js: cửa sổ app giữ cache lâu dài → bản cũ của app.js chạy với
        # index.html mới (lỗi "Cannot set properties of null")
        html = (UI_DIR / "index.html").read_text("utf-8")
        for name in ("app.css", "app.js", "icons.js", "logo.svg"):
            v = int((UI_DIR / name).stat().st_mtime) if (UI_DIR / name).exists() else 0
            html = html.replace(f"/app/static/{name}\"", f"/app/static/{name}?v={v}\"")
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})

    def _info(self) -> dict:
        return {
            "config": self.cfg.public(),
            "providers": providers.public(),
            "first_run": self.first_run,
            "version": __version__,
            "platform": sys.platform,
            "frozen": bool(getattr(sys, "frozen", False)),
            "data_dir": str(self.data),
            "extension_dir": str(self.extension_dir),
            "port": self.port,
            "port_conflict": self.port_conflict,
            "server_url": f"http://127.0.0.1:{self.port}",
            "restart_required": self.restart_required,
            "apply": self.apply_state,
        }

    async def bootstrap(self, _: web.Request) -> web.Response:
        return web.json_response(self._info())

    async def save_config(self, request: web.Request) -> web.Response:
        data = await _body(request)
        before = (self.cfg.port, str(self.cfg.data_path))
        try:
            self.cfg.update(data)
        except ValueError as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        cfgmod.save(self.cfg)
        self.first_run = False
        if (self.cfg.port, str(self.cfg.data_path)) != before:
            self.restart_required = True
        self.schedule_apply()
        return web.json_response({"ok": True, **self._info()})

    async def test_llm(self, request: web.Request) -> web.Response:
        d = await _body(request)
        key = d.get("api_key") or self.cfg.api_key
        if not key:
            return web.json_response({"ok": False, "error": "Chưa nhập API key"})
        model = (d.get("model") or self.cfg.model).strip()
        if not model:
            return web.json_response({"ok": False, "error": "Chưa chọn model"})
        base = (d.get("base_url") or self.cfg.base_url).rstrip("/")
        # thử đúng cách ứng dụng gọi khi dịch (JSON + tự bỏ tham số nhà cung cấp không nhận)
        tr = Translator(model=model, base_url=base, api_key=key, extra_body=providers.extra_body(base, d.get("thinking")))
        tr.client = AsyncOpenAI(base_url=base, api_key=key, timeout=60, max_retries=0)
        t0 = time.time()
        try:
            resp = await tr._create([
                {"role": "system", "content": 'Dịch sang tiếng Việt. Chỉ trả về JSON dạng {"vi": "..."}'},
                {"role": "user", "content": '{"en": "Hello, world!"}'}])
            text = (resp.choices[0].message.content or "").strip()
            try:
                text = str(parse_json(text).get("vi") or text)
            except ValueError:
                pass
            note = f" (bỏ tham số không hỗ trợ: {', '.join(sorted(tr.dropped))})" if tr.dropped else ""
            return web.json_response({"ok": True, "reply": text[:120] + note, "ms": round((time.time() - t0) * 1000)})
        except Exception as e:
            return web.json_response({"ok": False, "error": _err(e)})
        finally:
            await tr.client.close()

    async def list_models(self, request: web.Request) -> web.Response:
        """Danh sách model của nhà cung cấp (GET <base_url>/models) — cho ô chọn model."""
        d = await _body(request)
        key = d.get("api_key") or self.cfg.api_key or "none"
        base = (d.get("base_url") or self.cfg.base_url).rstrip("/")
        client = AsyncOpenAI(base_url=base, api_key=key, timeout=20, max_retries=0)
        try:
            ids = sorted({m.id.removeprefix("models/") async for m in client.models.list()})
            return web.json_response({"ok": True, "models": ids[:500]})
        except Exception as e:
            return web.json_response({"ok": False, "error": _err(e), "models": []})
        finally:
            await client.close()

    async def test_omni(self, request: web.Request) -> web.Response:
        d = await _body(request)
        url = (d.get("omni_url") or self.cfg.omni_url).rstrip("/")
        token = d.get("omni_token") or self.cfg.omni_token
        if not url:
            return web.json_response({"ok": False, "error": "Chưa nhập địa chỉ server OmniVoice"})
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        t0 = time.time()
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
                async with s.get(url + "/health", headers=headers) as r:
                    if r.status == 401:
                        return web.json_response({"ok": False, "error": "Sai token OmniVoice (server từ chối)"})
                    r.raise_for_status()
                    info = await r.json(content_type=None)
            return web.json_response({"ok": True, "voice_id": info.get("voice_id", ""), "info": info,
                                      "ms": round((time.time() - t0) * 1000)})
        except Exception as e:
            return web.json_response({"ok": False, "error": _err(e)})

    async def status(self, _: web.Request) -> web.Response:
        rt = self.app[RUNTIME]
        vids = []
        for vid, v in list(self.app[VIDEOS].items()):
            done = sum(w.state == "done" for w in v.windows)
            vids.append({
                "id": vid, "title": v.title, "status": v.status, "error": v.error, "note": v.note,
                "windows": len(v.windows), "done": done,
                "running": sum(w.state == "running" for w in v.windows),
                "playhead": round(v.playhead, 1), "duration": v.total,
                "idle": round(time.time() - v.last_seen, 1),
            })
        return web.json_response({
            "uptime": round(time.time() - self.started),
            "tts": rt.o.tts, "sps": rt.o.sps, "configured": rt.translator is not None,
            "apply": self.apply_state, "videos": vids, "port": self.port, "port_conflict": self.port_conflict,
        })

    async def library(self, _: web.Request) -> web.Response:
        items = await asyncio.to_thread(library.list_videos, self.work, self.out)
        missing = [x for x in items if not x["title"]][:24]
        if missing:
            await self._fetch_titles(missing)
        return web.json_response({"items": items, "data_dir": str(self.data)})

    async def _fetch_titles(self, items: list[dict]) -> None:
        """Video offline không lưu tiêu đề → hỏi oEmbed của YouTube (không cần key), lưu work/<id>/meta.json."""
        async def one(s: aiohttp.ClientSession, x: dict) -> None:
            meta_f = self.work / x["id"] / "meta.json"
            try:
                async with s.get("https://www.youtube.com/oembed",
                                 params={"url": f"https://www.youtube.com/watch?v={x['id']}", "format": "json"}) as r:
                    if r.status != 200:
                        return
                    j = await r.json(content_type=None)
            except Exception:
                return
            x["title"], x["author"] = j.get("title", ""), j.get("author_name", "")
            meta = {**(library._read_json(meta_f) or {}), "title": x["title"], "author": x["author"]}
            meta_f.write_text(json.dumps(meta, ensure_ascii=False), "utf-8")

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6)) as s:
                await asyncio.wait_for(asyncio.gather(*(one(s, x) for x in items)), 7)
        except Exception:
            pass

    def _vid(self, request: web.Request) -> str:
        vid = request.match_info["vid"]
        if not library.VID_RE.match(vid):
            raise web.HTTPBadRequest(text="video id")
        return vid

    async def video(self, request: web.Request) -> web.Response:
        vid = self._vid(request)
        info = await asyncio.to_thread(library.summarize, self.work, self.out, vid)
        if info is None:
            raise web.HTTPNotFound(text="video")
        tr = await asyncio.to_thread(library.transcript, self.work, vid)
        return web.json_response({**info, "segments": tr["segments"]})

    async def export(self, request: web.Request) -> web.Response:
        vid = self._vid(request)
        fmt = request.query.get("fmt", "srt_vi")
        info = await asyncio.to_thread(library.summarize, self.work, self.out, vid, False) or {}
        tr = await asyncio.to_thread(library.transcript, self.work, vid)
        try:
            ext, content = library.export(tr, fmt, info.get("title", ""))
        except ValueError:
            raise web.HTTPBadRequest(text="fmt") from None
        name = _safe_name(info.get("title") or vid) + ext
        return web.json_response({"filename": name, "content": content})

    async def delete(self, request: web.Request) -> web.Response:
        vid = self._vid(request)
        v = self.app[VIDEOS].pop(vid, None)
        if v:
            v.task.cancel()
            await asyncio.sleep(0.1)
        try:
            freed = await asyncio.to_thread(library.delete, self.work, vid)
        except FileNotFoundError:
            raise web.HTTPNotFound(text="video") from None
        print(f"[app] đã xoá dữ liệu video {vid} ({freed / 1e6:.1f} MB)", file=sys.stderr)
        return web.json_response({"ok": True, "freed": freed})

    async def open(self, request: web.Request) -> web.Response:
        d = await _body(request)
        what = d.get("what")
        if what == "data":
            target = str(self.data)
        elif what == "extension":
            target = str(self.extension_dir)
        elif what == "video" and library.VID_RE.match(d.get("vid", "")):
            target = str(self.work / d["vid"])
        elif what == "output" and library.VID_RE.match(d.get("vid", "")):
            outs = sorted(self.out.glob(f"{d['vid']}*.mp4"))
            if not outs:
                raise web.HTTPNotFound(text="output")
            target = str(outs[0])
        elif what in ("job", "job-folder") and d.get("id") in self.jobs.jobs:
            outp = Path(self.jobs.jobs[d["id"]].output or "")
            if not outp.name or not outp.exists():
                raise web.HTTPNotFound(text="output")
            target = str(outp if what == "job" else outp.parent)
        elif what == "out":
            self.out.mkdir(parents=True, exist_ok=True)
            target = str(self.out)
        elif what == "youtube" and library.VID_RE.match(d.get("vid", "")):
            t = int(float(d.get("t") or 0))
            meta = library._read_json(self.work / d["vid"] / "meta.json") or {}
            if len(d["vid"]) != 11 and str(meta.get("url", "")).startswith("http"):
                target = meta["url"]  # TikTok / Douyin… mở trang gốc
            elif localvid.is_local(str(meta.get("url", ""))) and Path(meta["url"]).is_file():
                target = meta["url"]  # video trên máy: mở bằng trình phát mặc định
            else:
                target = f"https://www.youtube.com/watch?v={d['vid']}" + (f"&t={t}s" if t > 0 else "")
        elif what == "url" and str(d.get("url", "")).startswith("https://"):
            target = d["url"]
        else:
            raise web.HTTPBadRequest(text="what")
        try:
            open_external(target)
        except Exception as e:
            return web.json_response({"ok": False, "error": _err(e)})
        return web.json_response({"ok": True, "target": target})

    async def get_logs(self, request: web.Request) -> web.Response:
        n = int(request.query.get("since", "0") or 0)
        return web.json_response({"lines": self.logs.since(n) if self.logs else []})


    # ---------- dịch offline / xuất video ----------
    def _resolve_url(self, raw: str) -> str | None:
        raw = raw.strip()
        vid = jobmod.video_id(raw)
        if vid and ("youtu" in raw or len(raw) == 11):
            return f"https://www.youtube.com/watch?v={vid}"
        m = re.search(r"https?://\S+", raw)  # chia sẻ từ TikTok / Douyin hay kèm chữ trước link
        if not m:
            return None
        url = m.group(0)
        # Douyin mở video dạng cửa sổ nổi (jingxuan?modal_id=…, user/…?modal_id=…) → yt-dlp chỉ nhận /video/<id>
        dy = re.search(r"douyin\.com/.*[?&](?:modal_id|vid)=(\d{8,})", url)
        if dy:
            return f"https://www.douyin.com/video/{dy.group(1)}"
        return url

    def douyin_cookies(self) -> dict[str, str]:
        """Cookie douyin.com của trình duyệt đã chọn — đọc lại mỗi lần (trình duyệt có thể vừa làm mới)."""
        return douyin.load_cookies(self.cfg.cookies_browser) if self.cfg.cookies_browser else {}

    def douyin_info(self, url: str) -> dict:
        return douyin.fetch_info(url, self.douyin_cookies())

    def _cookies(self, url: str) -> str | None:
        """Trình duyệt lấy cookie (chỉ cho Douyin — trang này bắt có cookie mới cho xem)."""
        return (self.cfg.cookies_browser or None) if "douyin.com" in url else None

    async def probe(self, request: web.Request) -> web.Response:
        d = await _body(request)
        raw = str(d.get("url", ""))
        path = localvid.resolve(raw)
        url = str(path) if path else self._resolve_url(raw)
        if not url:
            if re.match(r"^\s*['\"]?(/|~|[A-Za-z]:[\\/]|file://)", raw):
                return web.json_response({"ok": False, "error": "Không thấy file video này trên máy"})
            return web.json_response({"ok": False, "error": "Không thấy link video hay đường dẫn file trong ô"})
        info, err = None, None
        if path:  # video trên máy: đọc bằng ffmpeg, không cần mạng
            try:
                info = await asyncio.to_thread(localvid.info, path)
            except Exception as e:
                return web.json_response({"ok": False, "error": _err(e)})
        elif douyin.is_douyin(url):  # yt-dlp không lấy được Douyin → đọc trang chia sẻ điện thoại kèm cookie
            if not self.cfg.cookies_browser:
                return web.json_response({"ok": False, "error": (
                    "Douyin cần cookie trình duyệt. Mở douyin.com một lần trên Chrome (không cần đăng nhập), rồi vào "
                    "Cài đặt → Ứng dụng → \"Lấy cookie Douyin từ trình duyệt\" chọn Chrome.")})
            try:
                info = await asyncio.wait_for(asyncio.to_thread(self.douyin_info, url), 60)
            except douyin.DouyinError as e:
                msg = str(e)
                if msg == "cookie":
                    msg = (f"Douyin chưa nhận cookie của {self.cfg.cookies_browser}. Mở douyin.com trên trình duyệt đó, "
                           "xem một video cho trang tạo cookie, rồi bấm Kiểm tra lại.")
                return web.json_response({"ok": False, "error": msg})
            except Exception as e:
                return web.json_response({"ok": False, "error": f"Không đọc được Douyin: {_err(e)}"})
        elif tiktok.is_tiktok(url):  # yt-dlp hay bị TikTok chặn 403 → đọc trang bản iPhone trước
            try:
                info = await asyncio.wait_for(asyncio.to_thread(tiktok.fetch_info, url), 60)
            except Exception as e:
                print(f"[app] đọc TikTok kiểu iPhone lỗi ({_err(e)[:120]}) → thử yt-dlp", file=sys.stderr)
        for attempt in range(0 if info else 3):  # TikTok hay trả 403 một nhịp rồi lại được
            try:
                if "youtube.com/watch" in url:
                    info = await asyncio.wait_for(asyncio.to_thread(subs.extract_info, url), 60)
                else:  # giữ phiên (cookie) để tải video sau
                    info, ydl = await asyncio.wait_for(asyncio.to_thread(subs.open_info, url, self._cookies(url)), 60)
                    old = self.sessions.pop(jobmod.source_id(info), None)
                    if old:
                        old[1].close()
                    self.sessions[jobmod.source_id(info)] = (info, ydl)
                break
            except Exception as e:
                err = e
                if "403" not in str(e) and "429" not in str(e):
                    break
                await asyncio.sleep(1.5 * (attempt + 1))
        if info is None:
            msg = _err(err)
            low = msg.lower()
            if "douyin" in url and ("cookie" in low or "fresh" in low):
                msg = ("Douyin cần cookie trình duyệt. Mở douyin.com một lần trên Chrome (không cần đăng nhập), "
                       "rồi vào Cài đặt → Ứng dụng → \"Lấy cookie Douyin từ\" chọn Chrome."
                       if not self.cfg.cookies_browser else
                       f"Douyin vẫn từ chối cookie của {self.cfg.cookies_browser}. Mở douyin.com trên trình duyệt đó, "
                       "xem một video, rồi bấm Kiểm tra lại.")
            elif "could not find" in low and "cookies" in low or "failed to decrypt" in low:
                msg = f"Không đọc được cookie của {self.cfg.cookies_browser}: {msg[:160]}"
            elif "unsupported url" in low:
                msg = "Link này chưa hỗ trợ. Dán link của chính video (nút Chia sẻ → Sao chép liên kết)."
            return web.json_response({"ok": False, "error": msg})
        vid = jobmod.source_id(info)
        url = info.get("webpage_url") or url
        self.probe_cache[vid] = {**info, "_url": url}
        is_yt = (info.get("extractor_key") or "").lower().startswith("youtube")
        try:
            if not is_yt:
                raise RuntimeError
            _, kind, lang = subs.pick_track(info)
            caps = {"has_en": True, "caption_kind": kind, "caption_lang": lang}
        except RuntimeError:
            caps = {"has_en": False, "caption_kind": "", "caption_lang": ""}
        known = await asyncio.to_thread(library.summarize, self.work, self.out, vid, False)
        return web.json_response({
            "ok": True, "vid": vid, "url": url, "title": info.get("title") or info.get("description") or "",
            "duration": info.get("duration") or 0, "author": info.get("uploader") or info.get("channel") or "",
            "thumbnail": jobmod.thumb_of(info), "platform": info.get("extractor_key") or "",
            "is_youtube": is_yt, "asr_ready": bool(self.cfg.asr_url), **caps, "known": known,
        })

    def _thumb_url(self, vid: str) -> str | None:
        info = self.probe_cache.get(vid) or library._read_json(self.work / vid / "meta.json") or {}
        return jobmod.thumb_of(info) or None

    async def preview(self, request: web.Request) -> web.Response:
        d = await _body(request)
        vid = d.get("vid") if library.VID_RE.match(str(d.get("vid") or "")) else None
        style = bilingual.SubStyle.from_dict(d.get("style") or {})
        bg = await jobmod.thumbnail(self.data / ".cache/thumbs", vid, self._thumb_url(vid)) if vid else None
        vi, en = await asyncio.to_thread(jobmod.sample_lines, self.work, vid, style.lang)
        try:
            img = await asyncio.to_thread(jobmod.render_preview, self.data / ".cache/preview", bg, vi, en, style)
        except Exception as e:
            raise web.HTTPInternalServerError(text=_err(e)) from None
        return web.Response(body=img, content_type="image/jpeg", headers={"Cache-Control": "no-store"})

    # ---------- tab Máy chủ ----------
    async def servers_state(self, _: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(self.servers.public))

    async def servers_action(self, request: web.Request) -> web.Response:
        kind, action = request.match_info["kind"], request.match_info["action"]
        if kind not in ("llm", "stt", "tts"):
            raise web.HTTPBadRequest(text="kind")
        d = await _body(request)
        try:
            if action == "start":
                self.servers.start_local(kind, {k: v for k, v in d.items() if k in ("model", "voice")})
            elif action == "stop":
                await self.servers.stop_local(kind)
                if self.cfg.servers.get(kind) == "local":
                    self.cfg.servers = {**self.cfg.servers, kind: ""}
                    cfgmod.save(self.cfg)
            elif action == "colab":
                url = runtimes.colab_url(kind)
                try:
                    await asyncio.to_thread(open_external, url)
                except OSError as e:
                    return web.json_response({"ok": False, "error": _err(e), "url": url})
                return web.json_response({"ok": True, "url": url})
            elif action == "connect":
                res = await self.servers.connect_colab(kind, str(d.get("text") or ""))
                return web.json_response({"ok": True, **res, **self._info()})
            else:
                raise web.HTTPBadRequest(text="action")
        except (ValueError, RuntimeError, OSError, aiohttp.ClientError) as e:
            return web.json_response({"ok": False, "error": _err(e)})
        return web.json_response({"ok": True})

    async def test_asr(self, request: web.Request) -> web.Response:
        d = await _body(request)
        url = (d.get("asr_url") or self.cfg.asr_url).rstrip("/")
        if not url:
            return web.json_response({"ok": False, "error": "Chưa nhập địa chỉ server Whisper"})
        t0 = time.time()
        try:
            info = await asr.health(url, d.get("asr_token") or self.cfg.asr_token)
            return web.json_response({"ok": True, "info": info, "ms": round((time.time() - t0) * 1000)})
        except Exception as e:
            return web.json_response({"ok": False, "error": _err(e) or "không kết nối được"})

    async def list_jobs(self, _: web.Request) -> web.Response:
        return web.json_response({"jobs": self.jobs.list(), "defaults": self.cfg.export})

    async def new_job(self, request: web.Request) -> web.Response:
        d = await _body(request)
        kind = d.get("kind")
        opts = {k: v for k, v in (d.get("opts") or {}).items() if k in EXPORT_KEYS}
        url = ""
        if kind == "offline":
            vid = str(d.get("vid") or "")
            if vid not in self.probe_cache:
                return web.json_response({"ok": False, "error": "Bấm Kiểm tra link trước"}, status=400)
            url = self.probe_cache[vid]["_url"]
            if self.runtime().translator is None:
                return web.json_response({"ok": False, "error": "Chưa cấu hình mô hình dịch (API key / model) — vào Cài đặt"}, status=400)
        elif kind == "export":
            vid = str(d.get("vid", ""))
            if not library.VID_RE.match(vid) or not (self.work / vid / "live").is_dir():
                return web.json_response({"ok": False, "error": "Video chưa có bản xem trực tiếp"}, status=400)
        else:
            raise web.HTTPBadRequest(text="kind")
        busy = [j for j in self.jobs.jobs.values()
                if j.vid == vid and j.kind == kind and j.state in ("queued", "running")]
        if busy:
            return web.json_response({"ok": False, "error": "Video này đang được xử lý"}, status=409)
        self.cfg.export = {k: v for k, v in opts.items() if k not in ("until", "only_done", "src")}
        cfgmod.save(self.cfg)
        title = (self.probe_cache.get(vid) or {}).get("title") or str(d.get("title") or "")
        j = self.jobs.submit(kind, vid, url or f"https://www.youtube.com/watch?v={vid}", opts, title)
        return web.json_response({"ok": True, "job": j.public()})

    def _job(self, request: web.Request) -> str:
        jid = request.match_info["jid"]
        if jid not in self.jobs.jobs:
            raise web.HTTPNotFound(text="job")
        return jid

    async def cancel_job(self, request: web.Request) -> web.Response:
        self.jobs.cancel(self._job(request))
        return web.json_response({"ok": True})

    async def retry_job(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "job": self.jobs.retry(self._job(request)).public()})

    async def remove_job(self, request: web.Request) -> web.Response:
        self.jobs.remove(self._job(request))
        return web.json_response({"ok": True})


EXPORT_KEYS = {"sub", "size", "pos", "box", "height", "orig", "voice", "duck", "until", "only_done", "lang", "src"}


async def _body(request: web.Request) -> dict:
    try:
        d = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise web.HTTPBadRequest(text="json") from None
    if not isinstance(d, dict):
        raise web.HTTPBadRequest(text="json")
    return d


def _err(e: Exception) -> str:
    msg = str(e) or type(e).__name__
    return msg[:300]


def _safe_name(s: str) -> str:
    bad = '<>:"/\\|?*\n\r\t'
    out = "".join("_" if ch in bad else ch for ch in s).strip(" .")
    return (out or "transcript")[:120]
