"""dubAvid (ytdub-app) — ứng dụng desktop (Windows / Ubuntu): cửa sổ cài đặt + thư viện, chạy kèm server cho extension Chrome.

Một tiến trình: server aiohttp (API cho extension như `ytdub serve` + API giao diện) chạy ở luồng nền, cửa sổ
pywebview (WebView2 trên Windows, Qt WebEngine / GTK trên Linux) hiện giao diện HTML ở /app/. Không mở được cửa sổ
→ mở giao diện trong trình duyệt mặc định. Đóng cửa sổ = tắt server (extension thôi thuyết minh).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

from aiohttp import web

from .. import __version__
from . import config as cfgmod
from .server import Desktop, LogBuffer, _clean_env, resource_dir

APP_NAME = "dubAvid — Lồng tiếng mọi video"


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if sys.platform != "win32":  # như aiohttp: bỏ qua kết nối cũ đang chờ đóng (TIME_WAIT) sau khi tắt app
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


class ServerThread(threading.Thread):
    def __init__(self, desk: Desktop):
        super().__init__(daemon=True, name="ytdub-server")
        self.desk = desk
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.error: BaseException | None = None
        self.runner: web.AppRunner | None = None

    def run(self) -> None:
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._start())
        except BaseException as e:  # noqa: BLE001
            self.error = e
            self.ready.set()
            return
        self.ready.set()
        self.loop.run_forever()

    async def _start(self) -> None:
        d = self.desk
        self.runner = web.AppRunner(d.app, access_log=None)
        await self.runner.setup()
        port = d.cfg.port
        if not _port_free(port):
            # cổng của extension đang bận (vd `ytdub serve` khác đang chạy) → vẫn mở giao diện ở cổng ngẫu nhiên
            d.port_conflict, port = True, 0
        site = web.TCPSite(self.runner, "127.0.0.1", port)
        await site.start()
        d.port = self.runner.addresses[0][1]
        print(f"[app] dubAvid {__version__} · server http://127.0.0.1:{d.port} · dữ liệu {d.data}"
              + (f" · ! cổng {d.cfg.port} đang bận" if d.port_conflict else ""), file=sys.stderr)
        d.schedule_apply()
        asyncio.ensure_future(d.servers.autostart())  # dịch vụ đang chọn "Máy này" + đã cài → chạy lại

    def stop(self) -> None:
        async def _stop() -> None:
            try:
                await asyncio.wait_for(self.desk.servers.stop_all(), 20)  # tắt Ollama / Whisper / OmniVoice app mở
            except Exception:  # noqa: BLE001
                pass
            if self.runner:
                await self.runner.cleanup()

        if self.loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(_stop(), self.loop)
            try:
                fut.result(30)
            except Exception:
                pass
            self.loop.call_soon_threadsafe(self.loop.stop)


class JsApi:
    """Hàm Python gọi được từ giao diện (window.pywebview.api.*) — hộp thoại lưu file / chọn thư mục của hệ điều hành."""

    def __init__(self) -> None:
        self._window = None

    def save_file(self, filename: str, content: str) -> str:
        import webview

        kind = getattr(getattr(webview, "FileDialog", None), "SAVE", None) or webview.SAVE_DIALOG
        start = str(Path.home() / "Downloads") if (Path.home() / "Downloads").is_dir() else str(Path.home())
        res = self._window.create_file_dialog(kind, directory=start, save_filename=filename)
        if not res:
            return ""
        path = res if isinstance(res, str) else res[0]
        Path(path).write_text(content, "utf-8")
        return path

    def pick_folder(self) -> str:
        import webview

        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or webview.FOLDER_DIALOG
        res = self._window.create_file_dialog(kind)
        if not res:
            return ""
        return res if isinstance(res, str) else res[0]

    def pick_video(self) -> str:
        import webview

        from .localvid import VIDEO_EXT

        kind = getattr(getattr(webview, "FileDialog", None), "OPEN", None) or webview.OPEN_DIALOG
        start = next((str(p) for p in (Path.home() / "Videos", Path.home() / "Downloads", Path.home()) if p.is_dir()))
        types = ("Video (" + ";".join(f"*{e}" for e in VIDEO_EXT) + ")", "Tất cả file (*.*)")
        res = self._window.create_file_dialog(kind, directory=start, allow_multiple=False, file_types=types)
        if not res:
            return ""
        return res if isinstance(res, str) else res[0]


def _window(url: str, debug: bool) -> bool:
    """Mở cửa sổ ứng dụng; trả False nếu máy không mở được (thiếu WebView2 / Qt / GTK) để chuyển sang trình duyệt."""
    try:
        import webview
    except Exception as e:  # noqa: BLE001
        print(f"[app] không nạp được pywebview ({e}) → mở trong trình duyệt", file=sys.stderr)
        return False
    api = JsApi()
    icon = resource_dir() / "packaging" / "icon.png"
    try:
        win = webview.create_window(APP_NAME, url, js_api=api, width=1220, height=800, min_size=(940, 620),
                                    background_color="#0d1117", text_select=True)
        api._window = win
        kw = {"debug": debug, "private_mode": False,
              "storage_path": str(cfgmod.config_dir() / "webview")}
        if sys.platform.startswith("linux"):
            kw["gui"] = "qt"  # bản đóng gói kèm Qt WebEngine; GTK (gi) không có trong gói
            _qt_identity(icon)
        if icon.exists():
            kw["icon"] = str(icon)
        try:
            webview.start(**kw)
        except TypeError:  # pywebview cũ không có tham số icon / storage_path
            webview.start(debug=debug, gui=kw.get("gui"))
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[app] không mở được cửa sổ ({type(e).__name__}: {e}) → mở trong trình duyệt", file=sys.stderr)
        return False


_QT_APP = None
APP_ID = "dubavid"  # app_id (Wayland) / WM_CLASS (X11) — khớp tên file dubavid.desktop để dock hiện đúng logo


def _qt_identity(icon: Path) -> None:
    """Tạo QApplication trước pywebview (nó dùng lại instance có sẵn) để đặt tên + app_id + icon cửa sổ. Thiếu bước này
    GNOME không tìm được file .desktop tương ứng → dock hiện icon bánh răng."""
    try:
        from qtpy import QtWebEngineWidgets  # noqa: F401  phải nạp trước khi tạo QApplication (Qt bắt buộc)
        from qtpy.QtGui import QIcon
        from qtpy.QtWidgets import QApplication
    except Exception:  # noqa: BLE001
        return
    global _QT_APP
    # giữ tham chiếu ở mức module: biến cục bộ bị Python dọn ngay khi hàm trả về → QApplication bị huỷ, pywebview tạo
    # cái mới không tên → app_id "python3" → dock hiện bánh răng
    _QT_APP = app = QApplication.instance() or QApplication([APP_ID])
    app.setApplicationName(APP_ID)
    app.setApplicationDisplayName("dubAvid")
    app.setDesktopFileName(APP_ID)
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))


def install_desktop_entry() -> None:
    """Linux: thêm dubavid.desktop + icon vào thư mục của người dùng (không cần sudo) nếu chưa có / đã cũ — để menu ứng
    dụng và dock nhận ra cửa sổ, hiện logo. Bản cài bằng install.sh đã có file này thì chỉ cập nhật lệnh chạy."""
    if not sys.platform.startswith("linux"):
        return
    data = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share")
    icon_src = resource_dir() / "packaging" / "icon.png"
    icon_dst = data / "icons/hicolor/512x512/apps" / f"{APP_ID}.png"
    entry = data / "applications" / f"{APP_ID}.desktop"
    if getattr(sys, "frozen", False):
        exec_ = sys.executable
    else:
        exec_ = f"{sys.executable} -m ytdub.desktop.app"
    text = (f"[Desktop Entry]\nType=Application\nName=dubAvid\nGenericName=Lồng tiếng mọi video\n"
            f"Comment=Dịch và lồng tiếng Việt cho video YouTube, TikTok, Douyin…\nExec={exec_}\nIcon={APP_ID}\n"
            f"Terminal=false\nCategories=AudioVideo;Video;Utility;\nStartupWMClass={APP_ID}\n")
    try:
        if icon_src.exists() and (not icon_dst.exists() or icon_dst.read_bytes() != icon_src.read_bytes()):
            icon_dst.parent.mkdir(parents=True, exist_ok=True)
            icon_dst.write_bytes(icon_src.read_bytes())
        if not entry.exists() or entry.read_text("utf-8") != text:
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text(text, "utf-8")
    except OSError as e:
        print(f"[app] không tạo được lối tắt menu ({e})", file=sys.stderr)


def _window_subprocess(url: str, debug: bool) -> bool:
    """Linux: Qt WebEngine có thể làm sập cả tiến trình (driver GPU lệch, lỗi GLX của X11 — không bắt được bằng
    try/except). Mở cửa sổ ở tiến trình con: con chết sớm → trả False để mở trình duyệt, server vẫn sống."""
    import subprocess

    env = dict(os.environ)
    if os.getenv("YTDUB_GPU") != "1":  # giao diện nhẹ, tắt GPU cho chắc chạy trên mọi máy
        env.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
    cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "ytdub.desktop.app"]
    cmd += ["--window-only", url] + (["--debug"] if debug else [])
    t0 = time.time()
    code = subprocess.call(cmd, env=env)
    if code != 0 and time.time() - t0 < 15:
        print(f"[app] cửa sổ thoát lỗi (mã {code}) → mở trong trình duyệt", file=sys.stderr)
        return False
    return True


def main() -> None:
    p = argparse.ArgumentParser(prog="dubavid", description=APP_NAME)
    p.add_argument("--browser", action="store_true", help="mở giao diện trong trình duyệt thay vì cửa sổ riêng")
    p.add_argument("--debug", action="store_true", help="bật DevTools trong cửa sổ")
    p.add_argument("--window-only", metavar="URL", help=argparse.SUPPRESS)  # tiến trình con chỉ vẽ cửa sổ
    a = p.parse_args()
    if a.window_only:
        raise SystemExit(0 if _window(a.window_only, a.debug) else 3)

    if sys.platform == "win32":
        # ứng dụng không có console → mỗi lần gọi ffmpeg sẽ nháy một cửa sổ đen; mặc định ẩn cửa sổ tiến trình con
        import subprocess

        _init = subprocess.Popen.__init__

        def _no_window(self, *args, **kw):
            kw.setdefault("creationflags", 0x08000000)  # CREATE_NO_WINDOW
            _init(self, *args, **kw)

        subprocess.Popen.__init__ = _no_window

    logs = LogBuffer(sys.stderr)
    sys.stderr = logs  # bản Windows --windowed không có stderr (None) → log() của pipeline sẽ lỗi
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115

    install_desktop_entry()
    cfg, first = cfgmod.load()
    data = cfg.data_path
    data.mkdir(parents=True, exist_ok=True)
    os.chdir(data)  # pipeline dùng đường dẫn tương đối work/, .cache/

    secret = secrets.token_urlsafe(24)
    desk = Desktop(cfg, first, secret, logs)
    srv = ServerThread(desk)
    srv.start()
    srv.ready.wait(15)
    if srv.error:
        raise SystemExit(f"Không khởi động được server: {srv.error}")
    url = f"http://127.0.0.1:{desk.port}/app/#k={secret}"

    if a.browser:
        opened = False
    elif sys.platform.startswith("linux"):
        opened = _window_subprocess(url, a.debug)
    else:
        opened = _window(url, a.debug)
    if not opened:
        if sys.platform.startswith("linux"):
            clean = _clean_env().get("LD_LIBRARY_PATH")  # trình duyệt mở từ bản đóng gói không nạp nhầm thư viện
            if clean is None:
                os.environ.pop("LD_LIBRARY_PATH", None)
            else:
                os.environ["LD_LIBRARY_PATH"] = clean
        webbrowser.open(url)
        print(f"[app] giao diện: {url}\n[app] Ctrl+C để tắt", file=sys.stderr)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
    srv.stop()


if __name__ == "__main__":
    main()
