"""Đóng gói ứng dụng desktop cho hệ điều hành đang chạy (PyInstaller không build chéo: Windows build trên Windows).

    python packaging/build.py

Ra dist/:
- Linux:   dubavid-<ver>-linux-x86_64.tar.gz  (giải nén → ./install.sh tạo lối tắt trong menu ứng dụng)
- Windows: dubavid-<ver>-windows-x64.zip  + dubavid-<ver>-windows-setup.exe nếu máy có Inno Setup (iscc)
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "packaging"
DIST = ROOT / "dist"
sys.path.insert(0, str(ROOT))
from ytdub import __version__ as VER  # noqa: E402


def run(cmd: list[str]) -> None:
    print("$", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=ROOT)


def main() -> None:
    if not (PKG / "icon.png").exists() or not (PKG / "icon.ico").exists():
        run([sys.executable, str(PKG / "make_icon.py")])
    run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", str(DIST),
         "--workpath", str(ROOT / "build"), str(PKG / "dubavid.spec")])
    app = DIST / "dubavid"
    arch = platform.machine().lower().replace("amd64", "x86_64")
    if sys.platform == "win32":
        out = DIST / f"dubavid-{VER}-windows-x64"
        shutil.make_archive(str(out), "zip", DIST, "dubavid")
        print("→", f"{out}.zip")
        iscc = shutil.which("iscc") or next((str(p) for p in Path("C:/Program Files (x86)").glob("Inno Setup*/ISCC.exe")), None)
        if iscc:
            run([iscc, f"/DAppVersion={VER}", f"/DSourceDir={app}", f"/DOutDir={DIST}", str(PKG / "windows/dubavid.iss")])
        else:
            print("(không có Inno Setup → bỏ qua bản cài .exe)")
    else:
        shutil.copy(PKG / "linux/install.sh", app / "install.sh")
        shutil.copy(PKG / "linux/uninstall.sh", app / "uninstall.sh")
        shutil.copy(PKG / "icon.png", app / "dubavid.png")
        (app / "install.sh").chmod(0o755)
        (app / "uninstall.sh").chmod(0o755)
        out = DIST / f"dubavid-{VER}-linux-{arch}.tar.gz"
        with tarfile.open(out, "w:gz") as t:
            t.add(app, arcname="dubavid")
        print("→", out)


if __name__ == "__main__":
    main()
