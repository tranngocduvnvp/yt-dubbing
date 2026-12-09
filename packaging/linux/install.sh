#!/usr/bin/env bash
# Cài dubAvid cho người dùng hiện tại (không cần sudo): chép vào ~/.local/opt/dubavid, thêm lối tắt menu + lệnh `dubavid`.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/.local/opt/dubavid"
BIN="$HOME/.local/bin"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
APPS="$DATA/applications"
ICONS="$DATA/icons/hicolor/512x512/apps"

# gỡ bản cũ tên ytdub (giữ cấu hình + dữ liệu video)
rm -rf "$HOME/.local/opt/ytdub"
rm -f "$BIN/ytdub" "$APPS/ytdub.desktop" "$ICONS/ytdub.png"

if [ "$SRC" != "$DEST" ]; then
  mkdir -p "$(dirname "$DEST")"
  rm -rf "$DEST.new" && cp -a "$SRC" "$DEST.new"
  rm -rf "$DEST" && mv "$DEST.new" "$DEST"
fi
mkdir -p "$BIN" "$APPS" "$ICONS"
ln -sf "$DEST/dubavid" "$BIN/dubavid"
cp "$DEST/dubavid.png" "$ICONS/dubavid.png"
cat > "$APPS/dubavid.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=dubAvid
GenericName=Lồng tiếng mọi video
Comment=Dịch và lồng tiếng Việt cho video YouTube, TikTok, Douyin…
Exec=$DEST/dubavid
Icon=dubavid
Terminal=false
Categories=AudioVideo;Video;Utility;
StartupWMClass=dubavid
EOF
command -v update-desktop-database >/dev/null && update-desktop-database "$APPS" >/dev/null 2>&1 || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$DATA/icons/hicolor" >/dev/null 2>&1 || true
if command -v ldconfig >/dev/null && ! ldconfig -p | grep -q libxcb-cursor.so.0; then
  echo "Lưu ý: máy thiếu libxcb-cursor0 (Qt cần khi chạy X11). Cài bằng: sudo apt install libxcb-cursor0"
fi
echo "Đã cài dubAvid vào $DEST"
echo "Mở từ menu ứng dụng (tìm \"dubAvid\") hoặc chạy: $BIN/dubavid"
