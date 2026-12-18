"""Điểm vào của bản đóng gói (PyInstaller). `ytdub --cli …` chạy CLI cũ (vd `ytdub --cli serve`).

Windows (bản không có console): stderr ghi vào %LOCALAPPDATA%\\ytdub\\dubavid.log, crash tầng C (faulthandler) cũng vào
đó, lỗi làm app thoát → hộp thoại báo lỗi kèm đường dẫn log — trước đây app chết im lặng, không biết vì sao.
"""

import multiprocessing
import os
import sys
import traceback
from pathlib import Path


class _Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, s: str) -> int:
        for st in self.streams:
            try:
                st.write(s)
            except Exception:  # noqa: BLE001
                pass
        return len(s)

    def flush(self) -> None:
        for st in self.streams:
            try:
                st.flush()
            except Exception:  # noqa: BLE001
                pass


def _win_log() -> Path | None:
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    try:
        d = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData/Local") / "ytdub"
        d.mkdir(parents=True, exist_ok=True)
        path = d / "dubavid.log"
        f = open(path, "w", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stderr = f if sys.stderr is None else _Tee(sys.stderr, f)
        import faulthandler

        faulthandler.enable(f)
        return path
    except OSError:
        return None


def _msgbox(text: str) -> None:
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "dubAvid", 0x10)
    except Exception:  # noqa: BLE001
        pass


if __name__ == "__main__":
    multiprocessing.freeze_support()
    log = _win_log()
    try:
        if sys.argv[1:2] == ["--cli"]:
            del sys.argv[1]
            from ytdub.cli import main
        else:
            from ytdub.desktop.app import main
        main()
    except SystemExit as e:
        if log and e.code not in (None, 0):
            print(f"[app] thoát: {e.code}", file=sys.stderr)
            _msgbox(f"dubAvid không khởi động được:\n{e.code}\n\nNhật ký: {log}")
        raise
    except BaseException:
        traceback.print_exc()
        if log:
            _msgbox(f"dubAvid gặp lỗi:\n{traceback.format_exc()[-1500:]}\n\nNhật ký: {log}")
        raise
