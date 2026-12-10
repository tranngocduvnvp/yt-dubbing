"""Tab "Máy chủ": chạy 3 dịch vụ nặng của dubAvid — LLM dịch, STT (Whisper nghe), TTS (OmniVoice đọc).

Mỗi dịch vụ có 2 cách:
- **Máy này**: ứng dụng tự cài + tự chạy, không cần sudo, mọi thứ nằm trong <data>/runtimes/<dịch vụ>/.
    LLM  → Ollama (tải bản dựng sẵn nếu máy chưa có) + model; app gọi qua cổng /llm/v1 trong chính server app
           (ytdub.llm_proxy: tắt chế độ suy nghĩ, ép JSON).
    STT  → uv (tự tải) tạo môi trường Python 3.12 + faster-whisper (+ thư viện CUDA nếu có GPU NVIDIA) → asr/whisper_server.py
    TTS  → uv + torch CUDA + omnivoice → colab/omnivoice_server.py, giọng mẫu sinh bằng edge-tts
  Có sẵn server đang chạy ở cổng mặc định (vd bạn tự chạy) → dùng luôn, không cài.
- **Google Colab**: mở notebook trên Colab (từ GitHub của dự án), người dùng bấm Run all, ô cuối in một dòng
  `dubavid://connect?...` → dán vào app → app kiểm tra rồi lưu cấu hình.

Tiến trình con do app mở sẽ tắt khi tắt app. Cài xong một lần thì lần sau mở app tự chạy lại (nếu đang chọn "Máy này").
"""

from __future__ import annotations

import asyncio
import collections
import glob
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import urllib.parse
import zipfile
from pathlib import Path

import aiohttp

from .. import asr as asrmod
from .. import audio, llm_proxy

WIN = sys.platform == "win32"
REPO = "tranngocduvnvp/yt-dubbing"
COLAB_NB = {"llm": "colab/llm_colab.ipynb", "stt": "colab/whisper_colab.ipynb", "tts": "colab/omnivoice_colab.ipynb"}
PORTS = {"ollama": 11434, "stt": 8030, "tts": 8000}
LLM_MODELS = [
    {"id": "qwen3.5:9b", "name": "Qwen 3.5 9B", "size": 6.6, "vram": 10, "note": "Khuyên dùng · dịch Trung/Anh tốt"},
    {"id": "gemma4:12b", "name": "Gemma 4 12B", "size": 7.7, "vram": 12, "note": "Câu tiếng Việt tự nhiên, chậm hơn"},
    {"id": "qwen3.5:4b", "name": "Qwen 3.5 4B", "size": 3.3, "vram": 6, "note": "Nhanh, nhẹ · dịch kém hơn"},
    {"id": "qwen3.5:2b", "name": "Qwen 3.5 2B", "size": 2.7, "vram": 4, "note": "Máy yếu / không GPU"},
]
STT_MODELS = ["large-v3-turbo", "large-v3", "medium", "small"]
TTS_VOICES = {"vi-VN-HoaiMyNeural": "Nữ (Hoài My)", "vi-VN-NamMinhNeural": "Nam (Nam Minh)"}
REF_TEXT = ("Xin chào các bạn, hôm nay chúng ta sẽ cùng nhau tìm hiểu một chủ đề công nghệ rất thú vị. "
            "Hãy cùng bắt đầu ngay nhé.")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def colab_url(kind: str) -> str:
    return f"https://colab.research.google.com/github/{REPO}/blob/main/{COLAB_NB[kind]}"


def gpu_info() -> dict:
    """GPU NVIDIA: tên + VRAM (GB). nvidia-smi có thể hỏng (driver lệch) mà CUDA vẫn chạy → đọc thêm /proc."""
    info = {"nvidia": False, "name": "", "vram": None}
    smi = shutil.which("nvidia-smi") or (r"C:\Windows\System32\nvidia-smi.exe" if WIN else None)
    if smi and os.path.exists(smi):
        try:
            r = subprocess.run([smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0 and r.stdout.strip():
                name, mem = r.stdout.strip().splitlines()[0].rsplit(",", 1)
                return {"nvidia": True, "name": name.strip(), "vram": round(float(mem) / 1024, 1)}
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    for f in glob.glob("/proc/driver/nvidia/gpus/*/information"):
        m = re.search(r"Model:\s*(.+)", Path(f).read_text(errors="ignore"))
        info = {"nvidia": True, "name": m.group(1).strip() if m else "NVIDIA", "vram": None}
        break
    if info["nvidia"] and info["vram"] is None:  # đoán theo tên khi nvidia-smi hỏng
        m = re.search(r"(\d+)\s*GB", info["name"])
        guess = {"5060 Ti": 16, "4060 Ti": 16, "4090": 24, "3090": 24, "4080": 16, "T4": 15, "3060": 12, "4070": 12}
        info["vram"] = float(m.group(1)) if m else next((v for k, v in guess.items() if k in info["name"]), None)
    return info


def recommend_llm(gpu: dict) -> str:
    v = gpu.get("vram")
    if not gpu.get("nvidia"):
        return "qwen3.5:2b"
    if v is None or v >= 10:
        return "qwen3.5:9b"
    return "qwen3.5:4b" if v >= 6 else "qwen3.5:2b"


def parse_connect(text: str) -> dict:
    """Dòng `dubavid://connect?kind=..&url=..&token=..&model=..` ô cuối notebook in ra; không có thì đoán từ chữ
    (địa chỉ trycloudflare + token sau chữ 'token' / 'API key')."""
    m = re.search(r"dubavid://connect\?(\S+)", text)
    if m:
        q = urllib.parse.parse_qs(m.group(1))
        return {k: v[0] for k, v in q.items()}
    out = {}
    u = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com(/v1)?", text)
    if u:
        out["url"] = u.group(0)
    t = re.search(r"(?:token|api key|TOKEN)\S*\s*[:=]?\s*([A-Za-z0-9_\-]{12,})", text, re.I)
    if t:
        out["token"] = t.group(1)
    mm = re.search(r"Model:\s*(\S+)", text)
    if mm:
        out["model"] = mm.group(1)
    return out


class Service:
    def __init__(self, kind: str, root: Path):
        self.kind = kind
        self.dir = root / kind
        self.state = "idle"  # idle | installing | starting | running | error | stopped
        self.stage = ""
        self.progress: float | None = None
        self.error = ""
        self.external = False  # server có sẵn ngoài app (không do app mở)
        self.proc: asyncio.subprocess.Process | None = None
        self.task: asyncio.Task | None = None
        self.log: collections.deque[str] = collections.deque(maxlen=300)
        self.info: dict = {}

    def set(self, state: str | None = None, stage: str | None = None, progress: float | None | str = "keep") -> None:
        if state:
            self.state = state
        if stage is not None:
            self.stage = stage
            self.add_log(f"• {stage}")
        if progress != "keep":
            self.progress = progress

    def add_log(self, line: str) -> None:
        line = line.rstrip()
        if line:
            self.log.append(line[:400])

    def public(self) -> dict:
        return {"state": self.state, "stage": self.stage, "progress": self.progress, "error": self.error,
                "external": self.external, "ours": self.proc is not None and self.proc.returncode is None,
                "info": self.info, "log": list(self.log)[-80:]}


class Manager:
    def __init__(self, desk) -> None:
        self.desk = desk
        self.root = desk.data / "runtimes"
        self.svc = {k: Service(k, self.root) for k in ("llm", "stt", "tts")}
        self.ollama_proc: asyncio.subprocess.Process | None = None
        self._gpu: dict | None = None

    @property
    def gpu(self) -> dict:
        if self._gpu is None:
            self._gpu = gpu_info()
        return self._gpu

    def public(self) -> dict:
        c = self.desk.cfg
        return {
            "gpu": self.gpu,
            "services": {k: s.public() for k, s in self.svc.items()},
            "colab": {k: colab_url(k) for k in COLAB_NB},
            "modes": c.servers,
            "llm_models": LLM_MODELS, "llm_recommend": recommend_llm(self.gpu),
            "stt_models": STT_MODELS, "tts_voices": TTS_VOICES,
            "installed": {k: (self.root / k / ".installed").exists() for k in ("stt", "tts")}
                         | {"llm": self._ollama_bin() is not None},
            "current": {
                "llm": {"provider": c.provider, "base_url": c.base_url, "model": c.model},
                "stt": {"url": c.asr_url},
                "tts": {"engine": c.tts, "url": c.omni_url},
            },
        }

    # ------------------------------------------------------------ chạy lệnh / tải file
    async def _run(self, s: Service, cmd: list[str], env: dict | None = None, cwd: Path | None = None) -> None:
        s.add_log("$ " + " ".join(str(x) for x in cmd)[:300])
        p = await asyncio.create_subprocess_exec(*map(str, cmd), stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT, env=env, cwd=cwd)
        assert p.stdout is not None
        async for raw in p.stdout:
            s.add_log(raw.decode(errors="ignore"))
        if await p.wait() != 0:
            raise RuntimeError(f"Lệnh lỗi (mã {p.returncode}): {' '.join(map(str, cmd))[:160]} — xem nhật ký")

    async def _download(self, s: Service, url: str, dst: Path, lo: float = 0.0, hi: float = 1.0) -> Path:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(dst.suffix + ".part")
        s.add_log(f"tải {url}")
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_read=120)) as ses:
            async with ses.get(url) as r:
                r.raise_for_status()
                total = int(r.headers.get("Content-Length") or 0)
                got = 0
                with tmp.open("wb") as f:
                    async for chunk in r.content.iter_chunked(1 << 20):
                        f.write(chunk)
                        got += len(chunk)
                        if total:
                            s.progress = lo + (hi - lo) * got / total
        tmp.replace(dst)
        return dst

    async def _uv(self, s: Service) -> str:
        """Đường dẫn uv (quản lý Python): có sẵn trên máy, hoặc tải bản dựng sẵn (~15 MB) vào runtimes/bin."""
        found = shutil.which("uv")
        mine = self.root / "bin" / ("uv.exe" if WIN else "uv")
        if found:
            return found
        if mine.exists():
            return str(mine)
        s.set(stage="Tải uv (trình cài Python)")
        name = "uv-x86_64-pc-windows-msvc.zip" if WIN else "uv-x86_64-unknown-linux-gnu.tar.gz"
        pkg = await self._download(s, f"https://github.com/astral-sh/uv/releases/latest/download/{name}",
                                   self.root / "bin" / name)
        if WIN:
            with zipfile.ZipFile(pkg) as z:
                mine.write_bytes(z.read("uv.exe"))
        else:
            with tarfile.open(pkg) as t:
                m = next(x for x in t.getmembers() if x.name.endswith("/uv"))
                mine.write_bytes(t.extractfile(m).read())
            mine.chmod(0o755)
        pkg.unlink(missing_ok=True)
        return str(mine)

    async def _venv(self, s: Service, packages: list[list[str]], spec: str) -> Path:
        """Môi trường Python riêng của dịch vụ (cài một lần, ghi dấu .installed theo `spec`)."""
        py = s.dir / ".venv" / ("Scripts/python.exe" if WIN else "bin/python")
        mark = s.dir / ".installed"
        if py.exists() and mark.exists() and mark.read_text() == spec:
            return py
        uv = await self._uv(s)
        s.dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(self.root / "python"), UV_CACHE_DIR=str(self.root / "uv-cache"))
        if shutil.which("uv"):
            env.pop("UV_CACHE_DIR")  # uv có sẵn trên máy → dùng chung cache của nó (cài lại nhanh)
        if not py.exists():
            s.set(stage="Tạo môi trường Python 3.12", progress=None)
            await self._run(s, [uv, "venv", "--python", "3.12", str(s.dir / ".venv")], env=env)
        for i, pk in enumerate(packages):
            s.set(stage=f"Cài thư viện ({i + 1}/{len(packages)}): {' '.join(x for x in pk if not x.startswith('-'))[:80]}")
            await self._run(s, [uv, "pip", "install", "-p", str(py), *pk], env=env)
        mark.write_text(spec)
        return py

    @staticmethod
    def _cuda_env(py: Path) -> dict:
        """Thư viện CUDA cài bằng pip (nvidia-*) → LD_LIBRARY_PATH / PATH cho tiến trình con."""
        site = py.parent.parent / ("Lib/site-packages" if WIN else "lib")
        dirs = sorted({str(Path(p).parent) for p in glob.glob(str(site / "**/nvidia/*/" / ("bin/*.dll" if WIN else "lib/*.so*")),
                                                              recursive=True)})
        env = dict(os.environ)
        env.pop("LD_LIBRARY_PATH_ORIG", None)
        key = "PATH" if WIN else "LD_LIBRARY_PATH"
        env[key] = os.pathsep.join(dirs + [env.get(key, "")])
        env["PYTHONUNBUFFERED"] = "1"
        return env

    @staticmethod
    def _ffmpeg_dir(s: Service) -> Path:
        """Thư mục có lệnh `ffmpeg` (máy không cài ffmpeg → chép bản tĩnh của imageio-ffmpeg đặt đúng tên)."""
        sys_ff = shutil.which("ffmpeg")
        if sys_ff:
            return Path(sys_ff).parent
        d = s.dir / "bin"
        dst = d / ("ffmpeg.exe" if WIN else "ffmpeg")
        if not dst.exists():
            d.mkdir(parents=True, exist_ok=True)
            shutil.copy(audio.ffmpeg_exe(), dst)
            dst.chmod(0o755)
        return d

    async def _spawn(self, s: Service, cmd: list, env: dict, cwd: Path) -> asyncio.subprocess.Process:
        logf = (s.dir / "server.log").open("a", encoding="utf-8")
        kw = {"start_new_session": True} if not WIN else {"creationflags": 0x00000200 | 0x08000000}
        p = await asyncio.create_subprocess_exec(*map(str, cmd), stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT, env=env, cwd=cwd, **kw)

        async def pump() -> None:
            assert p.stdout is not None
            async for raw in p.stdout:
                line = raw.decode(errors="ignore")
                s.add_log(line)
                logf.write(line)
                logf.flush()
            await p.wait()
            logf.close()
            if s.proc is p and s.state in ("running", "starting"):
                s.set("error", f"Server đã dừng (mã {p.returncode}) — xem nhật ký")
                s.error = s.stage

        asyncio.ensure_future(pump())
        return p

    @staticmethod
    async def _wait_http(url: str, headers: dict | None = None, timeout: float = 600, proc=None) -> int:
        t0 = time.time()
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as ses:
            while time.time() - t0 < timeout:
                if proc is not None and proc.returncode is not None:
                    raise RuntimeError(f"Server dừng khi khởi động (mã {proc.returncode}) — xem nhật ký")
                try:
                    async with ses.get(url, headers=headers or {}) as r:
                        return r.status
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    await asyncio.sleep(2)
        raise RuntimeError("Server không lên sau " + f"{timeout:.0f}s")

    @staticmethod
    async def _probe(url: str, headers: dict | None = None) -> int | None:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as ses:
                async with ses.get(url, headers=headers or {}) as r:
                    return r.status
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            return None

    # ------------------------------------------------------------ điều khiển chung
    def start_local(self, kind: str, opts: dict) -> None:
        s = self.svc[kind]
        if s.task and not s.task.done():
            raise RuntimeError("Đang chạy rồi")
        s.error, s.external, s.progress = "", False, None
        s.set("installing", "Chuẩn bị…")
        fn = {"llm": self._llm_local, "stt": self._stt_local, "tts": self._tts_local}[kind]

        async def run() -> None:
            try:
                await fn(s, opts)
                s.set("running", s.stage, None)
                self.desk.cfg.servers = {**self.desk.cfg.servers, kind: "local"}
                self._save_opts(kind, opts)
            except asyncio.CancelledError:
                s.set("stopped", "Đã dừng", None)
            except Exception as e:  # noqa: BLE001
                s.error = str(e)[:400] or type(e).__name__
                s.set("error", s.error, None)
                log(f"[máy chủ] {kind}: {s.error}")

        s.task = asyncio.ensure_future(run())

    def _save_opts(self, kind: str, opts: dict) -> None:
        c = self.desk.cfg
        c.server_opts = {**c.server_opts, kind: {k: v for k, v in opts.items() if k in ("model", "voice")}}
        from . import config as cfgmod

        cfgmod.save(c)
        self.desk.schedule_apply()

    async def stop_local(self, kind: str) -> None:
        s = self.svc[kind]
        if s.task and not s.task.done():
            s.task.cancel()
        for p in ([s.proc] + ([self.ollama_proc] if kind == "llm" else [])):
            await _kill(p)
        s.proc = None
        if kind == "llm":
            self.ollama_proc = None
        s.external = False
        s.set("stopped", "Đã dừng", None)

    async def stop_all(self) -> None:
        for k in self.svc:
            try:
                await self.stop_local(k)
            except Exception:  # noqa: BLE001
                pass

    async def autostart(self) -> None:
        """Mở app: dịch vụ đang chọn "Máy này" và đã cài xong → chạy lại (không tự cài mới)."""
        c = self.desk.cfg
        for kind in ("stt", "tts", "llm"):
            if c.servers.get(kind) != "local":
                continue
            ready = self._ollama_bin() is not None if kind == "llm" else (self.root / kind / ".installed").exists()
            if ready:
                self.start_local(kind, dict(c.server_opts.get(kind) or {}))

    # ------------------------------------------------------------ LLM: Ollama
    def _ollama_bin(self) -> str | None:
        cands = [shutil.which("ollama"), str(self.root / "ollama" / ("ollama.exe" if WIN else "bin/ollama"))]
        if WIN:
            cands.append(os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"))
        else:
            cands += ["/usr/local/bin/ollama", "/usr/bin/ollama"]
        return next((c for c in cands if c and os.path.exists(c)), None)

    async def _install_ollama(self, s: Service) -> str:
        dst = self.root / "ollama"
        if WIN:
            pkg = await self._download(s, "https://ollama.com/download/ollama-windows-amd64.zip", dst / "ollama.zip",
                                       0.0, 0.5)
            s.set(stage="Giải nén Ollama", progress=None)
            await asyncio.to_thread(lambda: zipfile.ZipFile(pkg).extractall(dst))
        else:
            pkg = await self._download(s, "https://ollama.com/download/ollama-linux-amd64.tar.zst", dst / "ollama.tar.zst",
                                       0.0, 0.5)
            s.set(stage="Giải nén Ollama", progress=None)

            def unzst() -> None:
                import zstandard

                with pkg.open("rb") as f, zstandard.ZstdDecompressor().stream_reader(f) as zr:
                    tarfile.open(fileobj=zr, mode="r|").extractall(dst)

            await asyncio.to_thread(unzst)
            (dst / "bin/ollama").chmod(0o755)
        pkg.unlink(missing_ok=True)
        b = self._ollama_bin()
        if not b:
            raise RuntimeError("Giải nén Ollama xong nhưng không thấy file chạy")
        return b

    async def _llm_local(self, s: Service, opts: dict) -> None:
        model = opts.get("model") or recommend_llm(self.gpu)
        base = f"http://127.0.0.1:{PORTS['ollama']}"
        if await self._probe(base + "/api/version") == 200:
            s.external = self.ollama_proc is None
            s.set(stage="Dùng Ollama đang chạy trên máy")
        else:
            b = self._ollama_bin()
            if not b:
                s.set(stage="Tải Ollama (~1.7 GB, một lần)", progress=0.0)
                b = await self._install_ollama(s)
            s.set("starting", "Chạy Ollama", None)
            env = dict(os.environ, OLLAMA_HOST=f"127.0.0.1:{PORTS['ollama']}", OLLAMA_FLASH_ATTENTION="1",
                       OLLAMA_CONTEXT_LENGTH="16384", OLLAMA_KEEP_ALIVE="30m", OLLAMA_NUM_PARALLEL="2")
            s.dir.mkdir(parents=True, exist_ok=True)
            self.ollama_proc = s.proc = await self._spawn(s, [b, "serve"], env, s.dir)
            await self._wait_http(base + "/api/version", timeout=60, proc=s.proc)
        # tải model (hiện tiến độ)
        s.set("installing", f"Tải model {model}", 0.0)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_read=600)) as ses:
            async with ses.post(base + "/api/pull", json={"model": model, "stream": True}) as r:
                async for raw in r.content:
                    try:
                        ev = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if ev.get("error"):
                        raise RuntimeError(f"Ollama: {ev['error']}")
                    if ev.get("total"):
                        s.progress = ev.get("completed", 0) / ev["total"]
                    st = ev.get("status", "")
                    if st and not st.startswith("pulling") and st != s.stage:
                        s.add_log(st)
        s.set("starting", f"Nạp {model} vào GPU", None)
        llm_proxy.set_model(model)
        port = self.desk.port
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=600)) as ses:
            async with ses.post(f"http://127.0.0.1:{port}/llm/v1/chat/completions", json={
                    "model": model, "messages": [{"role": "user", "content": "Xin chào"}], "max_tokens": 5}) as r:
                if r.status != 200:
                    raise RuntimeError(f"Thử model lỗi: {(await r.text())[:200]}")
        c = self.desk.cfg
        c.provider, c.base_url, c.model = "local", f"http://127.0.0.1:{port}/llm/v1", model
        c.concurrency = min(c.concurrency, 2)
        c.price_in = c.price_out = 0.0
        s.info = {"model": model, "url": c.base_url}
        s.set(stage=f"Đang chạy {model} trên máy này")

    # ------------------------------------------------------------ STT: Whisper
    async def _stt_local(self, s: Service, opts: dict) -> None:
        url = f"http://127.0.0.1:{PORTS['stt']}"
        c = self.desk.cfg
        st = await self._probe(url + "/health")
        if st in (200, 401):
            if st == 401 and not (c.asr_url.rstrip("/") == url and c.asr_token):
                raise RuntimeError(f"Cổng {PORTS['stt']} đã có server Whisper đặt token — tắt nó, hoặc nhập token ở Cài đặt")
            s.external = True
            c.asr_url = url
            s.info = {"url": url}
            s.set(stage="Dùng server Whisper đang chạy trên máy")
            return
        gpu = self.gpu["nvidia"]
        # av 19 bỏ tham số metadata_errors mà faster-whisper 1.2 còn dùng → ghim av < 19
        pk = [["faster-whisper", "av<19"]] + ([["nvidia-cublas-cu12", "nvidia-cudnn-cu12==9.*"]] if gpu else [])
        py = await self._venv(s, pk, json.dumps(pk))
        src = _resource("asr/whisper_server.py")
        shutil.copy(src, s.dir / "whisper_server.py")
        model = opts.get("model") or "large-v3-turbo"
        s.set("starting", f"Chạy Whisper {model} (lần đầu tải model ~1.6 GB)", None)
        cmd = [py, "whisper_server.py", "--port", PORTS["stt"], "--model", model, "--idle-unload", "600",
               "--device", "cuda" if gpu else "cpu", "--compute-type", "float16" if gpu else "int8"]
        s.proc = await self._spawn(s, cmd, self._cuda_env(py), s.dir)
        await self._wait_http(url + "/health", timeout=60, proc=s.proc)
        c.asr_url, c.asr_token = url, ""
        s.info = {"url": url, "model": model}
        s.set(stage=f"Đang chạy Whisper {model} trên {'GPU' if gpu else 'CPU (chậm)'}")

    # ------------------------------------------------------------ TTS: OmniVoice
    async def _tts_local(self, s: Service, opts: dict) -> None:
        url = f"http://127.0.0.1:{PORTS['tts']}"
        c = self.desk.cfg
        st = await self._probe(url + "/health")
        if st in (200, 401):
            ok = st == 200 or (c.omni_url.rstrip("/") == url and c.omni_token and
                               await self._probe(url + "/health", {"Authorization": f"Bearer {c.omni_token}"}) == 200)
            if not ok:
                raise RuntimeError(f"Cổng {PORTS['tts']} đã có server OmniVoice khác (token lạ) — tắt nó, hoặc nhập "
                                   "token ở Cài đặt → Giọng đọc")
            s.external = True
            c.tts, c.omni_url = "omnivoice", url
            s.info = {"url": url}
            s.set(stage="Dùng server OmniVoice đang chạy trên máy")
            return
        gpu = self.gpu["nvidia"]
        idx = "https://download.pytorch.org/whl/cu128" if gpu else "https://download.pytorch.org/whl/cpu"
        pk = [["torch==2.9.1", "torchaudio==2.9.1", "--index-url", idx, "--extra-index-url", "https://pypi.org/simple",
               "--index-strategy", "unsafe-best-match"],
              ["omnivoice", "fastapi", "uvicorn[standard]"]]
        s.set(stage="Cài torch + OmniVoice (~3–5 GB, một lần)")
        py = await self._venv(s, pk, json.dumps(pk))
        shutil.copy(_resource("colab/omnivoice_server.py"), s.dir / "omnivoice_server.py")
        voice = opts.get("voice") or "vi-VN-HoaiMyNeural"
        ref = s.dir / f"ref_{voice}.wav"
        if not ref.exists():
            s.set(stage="Tạo giọng mẫu (edge-tts)")
            mp3 = await audio.synth(REF_TEXT, voice, 0, s.dir / "ref_cache")
            await asyncio.to_thread(subprocess.run, [audio.ffmpeg_exe(), "-y", "-v", "error", "-i", str(mp3), "-ac", "1",
                                                     "-ar", "24000", str(ref)], check=True)
        token = secrets.token_urlsafe(18)
        s.set("starting", "Chạy OmniVoice (lần đầu tải model ~2 GB, 1–3 phút)", None)
        # --token=…: token ngẫu nhiên có thể bắt đầu bằng "-" → argparse tưởng là tham số khác
        cmd = [py, "omnivoice_server.py", "--ref-audio", ref.name, "--ref-text", REF_TEXT, f"--token={token}",
               "--port", PORTS["tts"], "--host", "127.0.0.1", "--num-step", "32"]
        env = self._cuda_env(py)
        env["PATH"] = os.pathsep.join([str(self._ffmpeg_dir(s)), env.get("PATH", "")])  # pydub của omnivoice cần ffmpeg
        s.proc = await self._spawn(s, cmd, env, s.dir)
        t0 = time.time()
        while not any("[ready]" in x for x in s.log):  # chờ nạp model + warmup
            if s.proc.returncode is not None:
                raise RuntimeError(f"OmniVoice dừng khi khởi động (mã {s.proc.returncode}) — xem nhật ký")
            if time.time() - t0 > 1200:
                raise RuntimeError("OmniVoice không lên sau 20 phút")
            await asyncio.sleep(2)
        await self._wait_http(url + "/health", {"Authorization": f"Bearer {token}"}, timeout=60, proc=s.proc)
        c.tts, c.omni_url, c.omni_token = "omnivoice", url, token
        s.info = {"url": url, "voice": voice}
        s.set(stage=f"Đang chạy OmniVoice ({TTS_VOICES.get(voice, voice)}) trên {'GPU' if gpu else 'CPU (rất chậm)'}")

    # ------------------------------------------------------------ Colab
    async def connect_colab(self, kind: str, text: str) -> dict:
        d = parse_connect(text)
        url = (d.get("url") or "").rstrip("/")
        token = d.get("token") or ""
        if not url.startswith("https://"):
            raise ValueError("Không thấy địa chỉ https://… trong chữ vừa dán — dán dòng dubavid://connect… ô cuối in ra")
        c = self.desk.cfg
        h = {"Authorization": f"Bearer {token}"} if token else {}
        if kind == "llm":
            base = url if url.endswith("/v1") else url + "/v1"
            st = await self._probe(base + "/models", h)
            if st != 200:
                raise RuntimeError(f"Không gọi được LLM trên Colab (HTTP {st}) — notebook còn chạy? token đúng?")
            c.provider, c.base_url, c.api_key = "colab", base, token
            c.model = d.get("model") or c.model
            c.concurrency, c.price_in, c.price_out = min(c.concurrency, 2), 0.0, 0.0
        elif kind == "stt":
            await asrmod.health(url, token)
            c.asr_url, c.asr_token = url, token
        else:
            st = await self._probe(url + "/health", h)
            if st != 200:
                raise RuntimeError(f"Không gọi được OmniVoice trên Colab (HTTP {st}) — notebook còn chạy? token đúng?")
            c.tts, c.omni_url, c.omni_token = "omnivoice", url, token
        await self.stop_local(kind) if self.svc[kind].proc else None
        c.servers = {**c.servers, kind: "colab"}
        from . import config as cfgmod

        cfgmod.save(c)
        self.desk.schedule_apply()
        s = self.svc[kind]
        s.set("idle", f"Đã kết nối Colab: {url}", None)
        return {"url": url, "model": d.get("model")}


def _resource(rel: str) -> Path:
    from .server import resource_dir

    return resource_dir() / rel


async def _kill(p) -> None:
    if p is None or p.returncode is not None:
        return
    try:
        if WIN:
            p.terminate()
        else:
            os.killpg(p.pid, signal.SIGTERM)
        await asyncio.wait_for(p.wait(), 10)
    except (ProcessLookupError, asyncio.TimeoutError, OSError):
        try:
            if WIN:
                p.kill()
            else:
                os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
            pass


__all__ = ["Manager", "colab_url", "gpu_info", "parse_connect"]
