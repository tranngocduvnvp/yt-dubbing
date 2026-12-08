#!/usr/bin/env bash
# Chạy server Whisper cho ytdub (video không có phụ đề). Mặc định dùng venv của ~/whisper-turbo (đã có faster-whisper
# + thư viện CUDA). Máy khác: tạo venv riêng `python -m venv asr/.venv && asr/.venv/bin/pip install faster-whisper
# nvidia-cublas-cu12 nvidia-cudnn-cu12` rồi `ASR_VENV=asr/.venv asr/run.sh`. Không có GPU: DEVICE=cpu COMPUTE_TYPE=int8.
set -euo pipefail
cd "$(dirname "$0")"
VENV="${ASR_VENV:-$HOME/whisper-turbo/.venv}"
PY="$VENV/bin/python"
# CTranslate2 cần cuDNN/cuBLAS; lấy từ wheel nvidia trong venv thay vì đòi cài hệ thống
LIBS=$("$PY" -c "
import os,site,glob
p=site.getsitepackages()[0]
print(os.pathsep.join(sorted(set(os.path.dirname(f) for f in glob.glob(p+'/nvidia/*/lib/*.so*')))))")
export LD_LIBRARY_PATH="${LIBS}${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec "$PY" whisper_server.py \
  --port "${PORT:-8030}" \
  --model "${MODEL:-large-v3-turbo}" \
  --device "${DEVICE:-cuda}" \
  --compute-type "${COMPUTE_TYPE:-float16}" \
  --idle-unload "${IDLE_UNLOAD:-600}" "$@"
