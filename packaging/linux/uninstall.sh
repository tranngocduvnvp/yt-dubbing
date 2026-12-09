#!/usr/bin/env bash
# Gỡ dubAvid (giữ nguyên cấu hình ~/.config/ytdub và dữ liệu video ~/.local/share/ytdub).
set -euo pipefail
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
rm -rf "$HOME/.local/opt/dubavid" "$HOME/.local/opt/ytdub"
rm -f "$HOME/.local/bin/dubavid" "$HOME/.local/bin/ytdub" "$DATA/applications/dubavid.desktop" \
  "$DATA/applications/ytdub.desktop" "$DATA/icons/hicolor/512x512/apps/dubavid.png" \
  "$DATA/icons/hicolor/512x512/apps/ytdub.png"
echo "Đã gỡ dubAvid. Cấu hình (~/.config/ytdub) và dữ liệu video vẫn còn — tự xoá nếu muốn."
