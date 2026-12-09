#!/usr/bin/env bash
# Build bản Windows ngay trên Linux (Docker + Wine): ra dist/dubavid-<ver>-windows-x64.zip và -windows-setup.exe.
# Chỉ build được, không chạy thử được cửa sổ (Wine không có WebView2) — nên thử lại trên máy Windows thật.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
trap 'docker run --rm -v "$WORK":/w alpine rm -rf /w/* >/dev/null 2>&1; rm -rf "$WORK"' EXIT
VER="$(python3 -c 'import sys; sys.path.insert(0, "'"$ROOT"'"); from ytdub import __version__; print(__version__)')"

tar -C "$ROOT" -cf - --exclude=.venv --exclude=work --exclude=out --exclude=.cache --exclude=dist --exclude=build \
  --exclude=.git --exclude=.env --exclude=__pycache__ --exclude=.pytest_cache . | tar -xf - -C "$WORK"

# numpy mới gọi hàm ucrtbase mà Wine 9 chưa có → ghim numpy 2.1.3 chỉ cho lúc build trong Wine
docker run --rm -v "$WORK":/src -e WINEDEBUG=-all -e PYTHONUTF8=1 -e PYTHONIOENCODING=utf-8 tobix/pywine:3.12 bash -c '
  set -e; cd /src
  wine python -m pip install -q -e ".[desktop,build]" "numpy==2.1.3"
  wine python packaging/build.py
  chmod -R a+rwX /src'
docker run --rm -v "$WORK":/work amake/innosetup /DAppVersion="$VER" '/DSourceDir=Z:\work\dist\dubavid' \
  '/DOutDir=Z:\work\dist' packaging/windows/dubavid.iss

mkdir -p "$ROOT/dist"
cp "$WORK/dist/dubavid-$VER-windows-x64.zip" "$WORK/dist/dubavid-$VER-windows-setup.exe" "$ROOT/dist/"
ls -la "$ROOT/dist/"*windows*
