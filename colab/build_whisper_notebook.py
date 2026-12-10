"""Sinh colab/whisper_colab.ipynb từ asr/whisper_server.py (sửa server xong chạy lại:
python colab/build_whisper_notebook.py)."""

import json
from pathlib import Path

HERE = Path(__file__).parent
SERVER = (HERE.parent / "asr" / "whisper_server.py").read_text("utf-8")


def md(src: str) -> dict:
    return {"cell_type": "markdown", "metadata": {}, "source": src.strip("\n")}


def code(src: str, hide: bool = False) -> dict:
    meta = {"cellView": "form"} if hide else {}
    return {"cell_type": "code", "metadata": meta, "execution_count": None, "outputs": [], "source": src.strip("\n")}


cells = [
    md("""
# 👂 Whisper server cho ytdub (nghe video không có phụ đề)

Dùng khi máy bạn không có GPU: video TikTok, Douyin, video tiếng Trung… được Whisper trên Colab nghe ra chữ, rồi ứng
dụng ytdub dịch + lồng giọng như thường.

**Cách dùng:**
1. Menu **Runtime → Change runtime type → T4 GPU** → Save.
2. Menu **Runtime → Run all** (Ctrl+F9). Chờ ~2–3 phút (cài thư viện + tải model ~1.6 GB).
3. Ô cuối in ra **địa chỉ** và **token** → mở ứng dụng ytdub → **Cài đặt → Whisper** → dán vào 2 ô → *Kiểm tra Whisper*
   → *Lưu cài đặt*.

Giữ tab này mở trong lúc dịch. Colab miễn phí tự ngắt sau một thời gian → chạy lại *Run all*, địa chỉ sẽ đổi (token
giữ nguyên nếu bạn tự đặt ở ô *Cấu hình*).

Chạy chung một phiên Colab với OmniVoice cũng được (T4 16 GB đủ cho cả hai): mở notebook này trong cùng tab, chạy sau
notebook OmniVoice — server Whisper dùng cổng 8030, OmniVoice cổng 8000.
"""),
    code("""
#@title ⚙ Cấu hình
MODEL = "large-v3-turbo"  #@param ["large-v3-turbo", "large-v3", "medium", "small"]
#@markdown large-v3-turbo = nhanh, chính xác gần bằng large-v3 (khuyên dùng) · large-v3 = chính xác nhất, chậm hơn ~3 lần
BEAM_SIZE = 5  #@param [1, 5] {type:"raw"}
#@markdown 5 = chính xác hơn · 1 = nhanh hơn
TOKEN = ""  #@param {type:"string"}
#@markdown Để trống = tự sinh token ngẫu nhiên (mỗi lần Run all một token mới).
""", hide=True),
    code("""
#@title 1. Kiểm tra GPU + cài thư viện
import subprocess, sys
gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"], capture_output=True, text=True)
assert gpu.returncode == 0, "Chưa bật GPU: Runtime → Change runtime type → T4 GPU, rồi Run all lại."
print("GPU:", gpu.stdout.strip())
!pip install -q faster-whisper
!test -f /content/cloudflared || wget -q -O /content/cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 && chmod +x /content/cloudflared
# CTranslate2 (lõi của faster-whisper) cần cuDNN/cuBLAS của CUDA 12 — Colab đôi khi thiếu → cài bản pip
import ctypes
try:
    ctypes.CDLL("libcudnn_ops.so.9"); ctypes.CDLL("libcublas.so.12")
except OSError:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "nvidia-cublas-cu12", "nvidia-cudnn-cu12==9.*"],
                   check=True)
print("✅ Cài xong")
""", hide=True),
    code("%%writefile /content/whisper_server.py\n" + SERVER),
    code("""
#@title 2. Chạy server Whisper (tải model lần đầu ~1 phút)
import glob, os, secrets, site, time, requests
TOKEN = TOKEN.strip() or secrets.token_urlsafe(18)
try:
    asr_server.kill()
except NameError:
    pass
# đường dẫn thư viện CUDA cài bằng pip (nếu có) cho CTranslate2
libs = sorted({os.path.dirname(p) for sp in site.getsitepackages() for p in glob.glob(sp + "/nvidia/*/lib/*.so*")})
env = dict(os.environ, LD_LIBRARY_PATH=":".join(libs + [os.environ.get("LD_LIBRARY_PATH", "")]))
cmd = [sys.executable, "/content/whisper_server.py", "--port", "8030", "--model", MODEL, "--beam-size", str(BEAM_SIZE),
       "--token", TOKEN, "--idle-unload", "0"]
alog = open("/content/whisper.log", "w")
asr_server = subprocess.Popen(cmd, stdout=alog, stderr=subprocess.STDOUT, env=env)
H = {"Authorization": f"Bearer {TOKEN}"}
for _ in range(60):
    try:
        if requests.get("http://127.0.0.1:8030/health", headers=H, timeout=3).ok:
            break
    except Exception:
        pass
    if asr_server.poll() is not None:
        print(open("/content/whisper.log").read()[-3000:])
        raise RuntimeError("Server dừng khi khởi động — xem log ở trên")
    time.sleep(1)

# gửi 2 giây âm thanh thử để nạp model ngay (lần dịch đầu khỏi chờ)
t0 = time.time()
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-ac", "1",
                "-ar", "16000", "/content/warmup.wav"], check=True)
r = requests.post("http://127.0.0.1:8030/transcribe?language=zh", headers=H, data=open("/content/warmup.wav", "rb"),
                  timeout=900)
assert r.ok, r.text
print(f"✅ Server chạy, model {MODEL} đã nạp sau {time.time() - t0:.0f}s")
print(requests.get("http://127.0.0.1:8030/health", headers=H, timeout=5).json())
""", hide=True),
    code("""
#@title 3. Mở đường hầm ra Internet → lấy địa chỉ dán vào ứng dụng
import re
try:
    asr_tunnel.kill()
except NameError:
    pass
tlog = open("/content/whisper_tunnel.log", "w")
asr_tunnel = subprocess.Popen(["/content/cloudflared", "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8030"],
                              stdout=tlog, stderr=subprocess.STDOUT)
URL = None
for _ in range(60):
    m = re.search(r"https://[a-z0-9-]+\\.trycloudflare\\.com", open("/content/whisper_tunnel.log").read())
    if m:
        URL = m.group(0)
        break
    time.sleep(1)
assert URL, "Không mở được tunnel:\\n" + open("/content/whisper_tunnel.log").read()[-2000:]
for _ in range(30):  # DNS của tunnel mới cần vài giây
    try:
        if requests.get(URL + "/health", headers=H, timeout=10).ok:
            break
    except Exception:
        pass
    time.sleep(2)
print(requests.get(URL + "/health", headers=H, timeout=10).json())
print("\\n" + "=" * 70)
print("Ứng dụng ytdub → Cài đặt → Whisper:\\n")
print(f"  Địa chỉ server Whisper:  {URL}")
print(f"  Token Whisper:           {TOKEN}")
print("\\nCách nhanh: dubAvid → tab Máy chủ → STT → Google Colab → dán dòng dưới đây → Kết nối:\\n")
import urllib.parse as _up
print("dubavid://connect?" + _up.urlencode({"kind": "stt", "url": URL, "token": TOKEN}))
print("=" * 70)
""", hide=True),
    code("""
#@title 4. Giữ phiên + xem log (để ô này chạy; bấm ■ để dừng)
import time
seen = 0
while True:
    if asr_server.poll() is not None:
        print("⚠ Server đã dừng — chạy lại ô 2 và 3"); break
    if asr_tunnel.poll() is not None:
        print("⚠ Tunnel đã dừng — chạy lại ô 3 (địa chỉ sẽ đổi)"); break
    lines = open("/content/whisper.log").read().splitlines()
    for l in lines[seen:]:
        print(l)
    seen = len(lines)
    time.sleep(10)
""", hide=True),
]

nb = {
    "cells": cells,
    "metadata": {
        "accelerator": "GPU",
        "colab": {"provenance": [], "gpuType": "T4"},
        "kernelspec": {"display_name": "Python 3", "name": "python3"},
        "language_info": {"name": "python"},
    },
    "nbformat": 4,
    "nbformat_minor": 0,
}
(HERE / "whisper_colab.ipynb").write_text(json.dumps(nb, ensure_ascii=False, indent=1), "utf-8")
print("→", HERE / "whisper_colab.ipynb")
