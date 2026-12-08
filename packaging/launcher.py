"""Điểm vào của bản đóng gói (PyInstaller). `ytdub --cli …` chạy CLI cũ (vd `ytdub --cli serve`)."""

import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    if sys.argv[1:2] == ["--cli"]:
        del sys.argv[1]
        from ytdub.cli import main
    else:
        from ytdub.desktop.app import main
    main()
