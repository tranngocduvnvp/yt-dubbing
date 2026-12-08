#!/usr/bin/env bash
# Gỡ ytdub (giữ nguyên cấu hình ~/.config/ytdub và dữ liệu video ~/.local/share/ytdub).
set -euo pipefail
rm -rf "$HOME/.local/opt/ytdub"
rm -f "$HOME/.local/bin/ytdub" "${XDG_DATA_HOME:-$HOME/.local/share}/applications/ytdub.desktop" \
  "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/512x512/apps/ytdub.png"
echo "Đã gỡ ytdub. Cấu hình (~/.config/ytdub) và dữ liệu video vẫn còn — tự xoá nếu muốn."
