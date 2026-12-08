#!/usr/bin/env bash
# Cài ytdub cho người dùng hiện tại (không cần sudo): chép vào ~/.local/opt/ytdub, thêm lối tắt menu + lệnh `ytdub`.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/.local/opt/ytdub"
BIN="$HOME/.local/bin"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONS="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/512x512/apps"

if [ "$SRC" != "$DEST" ]; then
  mkdir -p "$(dirname "$DEST")"
  rm -rf "$DEST.new" && cp -a "$SRC" "$DEST.new"
  rm -rf "$DEST" && mv "$DEST.new" "$DEST"
fi
mkdir -p "$BIN" "$APPS" "$ICONS"
ln -sf "$DEST/ytdub" "$BIN/ytdub"
cp "$DEST/ytdub.png" "$ICONS/ytdub.png"
cat > "$APPS/ytdub.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=ytdub
GenericName=Thuyết minh YouTube
Comment=Xem YouTube tiếng Anh, nghe giọng Việt
Exec=$DEST/ytdub
Icon=ytdub
Terminal=false
Categories=AudioVideo;Video;Utility;
StartupWMClass=ytdub
EOF
command -v update-desktop-database >/dev/null && update-desktop-database "$APPS" >/dev/null 2>&1 || true
if command -v ldconfig >/dev/null && ! ldconfig -p | grep -q libxcb-cursor.so.0; then
  echo "Lưu ý: máy thiếu libxcb-cursor0 (Qt cần khi chạy X11). Cài bằng: sudo apt install libxcb-cursor0"
fi
echo "Đã cài ytdub vào $DEST"
echo "Mở từ menu ứng dụng (tìm \"ytdub\") hoặc chạy: $BIN/ytdub"
