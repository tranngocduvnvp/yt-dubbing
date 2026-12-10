"""Sinh colab/omnivoice_colab.ipynb từ omnivoice_server.py (sửa server xong chạy lại: python colab/build_notebook.py)."""

import json
from pathlib import Path

HERE = Path(__file__).parent
SERVER = (HERE / "omnivoice_server.py").read_text("utf-8")


def md(src: str) -> dict:
    return {"cell_type": "markdown", "metadata": {}, "source": src.strip("\n")}


def code(src: str, hide: bool = False) -> dict:
    meta = {"cellView": "form"} if hide else {}
    return {"cell_type": "code", "metadata": meta, "execution_count": None, "outputs": [], "source": src.strip("\n")}


cells = [
    md("""
# 🎙️ OmniVoice TTS server cho ytdub

**Cách dùng:**
1. Menu **Runtime → Change runtime type → T4 GPU** (hoặc GPU tốt hơn) → Save.
2. Chọn giọng ở ô *Cấu hình* bên dưới (mặc định giọng nữ).
3. Menu **Runtime → Run all** (Ctrl+F9). Chờ ~3–5 phút (cài thư viện + tải model lần đầu).
4. Ô cuối in ra 2 dòng `OMNIVOICE_URL=…` và `OMNIVOICE_TOKEN=…` → dán vào file `.env` của ytdub, rồi chạy:
   `.venv/bin/ytdub "LINK_YOUTUBE" --tts omnivoice`

Giữ tab này mở trong lúc dịch. Colab miễn phí tự ngắt sau một thời gian không dùng → chạy lại *Run all*, URL sẽ đổi.
"""),
    code("""
#@title ⚙️ Cấu hình
GIONG = "Nữ (HoaiMy)"  #@param ["Nữ (HoaiMy)", "Nam (NamMinh)", "Tải lên file giọng mẫu"]
#@markdown Nếu tải lên: file wav/mp3 tiếng Việt 3–10 giây, một người nói, không nhạc nền. Lời của file (để trống = Whisper tự nghe):
LOI_GIONG_MAU = ""  #@param {type:"string"}
NUM_STEP = 32  #@param [16, 32] {type:"raw"}
#@markdown 32 = chất lượng chuẩn · 16 = nhanh gấp đôi, hơi kém hơn
TOKEN = ""  #@param {type:"string"}
#@markdown Để trống = tự sinh token ngẫu nhiên.
""", hide=True),
    code("""
#@title 1. Kiểm tra GPU + cài thư viện
import subprocess, sys
gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"], capture_output=True, text=True)
assert gpu.returncode == 0, "Chưa bật GPU: Runtime → Change runtime type → T4 GPU, rồi Run all lại."
print("GPU:", gpu.stdout.strip())
!pip install -q omnivoice fastapi "uvicorn[standard]" edge-tts
!test -f /content/cloudflared || wget -q -O /content/cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 && chmod +x /content/cloudflared
print("✅ Cài xong")
""", hide=True),
    code("%%writefile /content/omnivoice_server.py\n" + SERVER),
    code("""
#@title 2. Chuẩn bị giọng mẫu
import asyncio, os, subprocess
os.chdir("/content")
REF_TEXT = None
if GIONG.startswith("Tải lên"):
    from google.colab import files
    print("Chọn file giọng mẫu tiếng Việt (3–10 giây):")
    up = files.upload()
    src = list(up.keys())[0]
    REF_TEXT = LOI_GIONG_MAU.strip() or None
else:
    import edge_tts
    voice = "vi-VN-HoaiMyNeural" if "HoaiMy" in GIONG else "vi-VN-NamMinhNeural"
    REF_TEXT = ("Xin chào các bạn, hôm nay chúng ta sẽ cùng nhau tìm hiểu một chủ đề công nghệ rất thú vị. "
                "Hãy cùng bắt đầu ngay nhé.")
    async def _make():
        for i in range(6):
            try:
                return await edge_tts.Communicate(REF_TEXT, voice).save("ref_src.mp3")
            except Exception as e:
                print("edge-tts lỗi, thử lại…", type(e).__name__)
                await asyncio.sleep(2 * (i + 1))
        raise RuntimeError("edge-tts không tạo được giọng mẫu, chạy lại ô này")
    await _make()
    src = "ref_src.mp3"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-ac", "1", "-ar", "24000", "ref.wav"], check=True)
from IPython.display import Audio, display
display(Audio("ref.wav"))
print("✅ Giọng mẫu:", GIONG, "|", REF_TEXT or "(Whisper sẽ tự nghe lời)")
""", hide=True),
    code("""
#@title 3. Chạy server OmniVoice (tải model lần đầu ~1–2 phút)
import secrets, time, subprocess, requests, base64, io
TOKEN = TOKEN.strip() or secrets.token_urlsafe(16)
try:
    server.kill()
except NameError:
    pass
cmd = [sys.executable, "/content/omnivoice_server.py", "--ref-audio", "/content/ref.wav", "--token", TOKEN,
       "--port", "8000", "--num-step", str(NUM_STEP)]
if REF_TEXT:
    cmd += ["--ref-text", REF_TEXT]
log = open("/content/server.log", "w")
server = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
t0 = time.time()
while True:
    txt = open("/content/server.log").read()
    if "[ready]" in txt:
        break
    if server.poll() is not None:
        print(txt[-3000:])
        raise RuntimeError("Server dừng khi khởi động — xem log ở trên")
    time.sleep(3)
print(f"✅ Server chạy sau {time.time() - t0:.0f}s")
print("\\n".join(l for l in txt.splitlines() if l.startswith("[")))

H = {"Authorization": f"Bearer {TOKEN}"}
r = requests.post("http://127.0.0.1:8000/tts", headers=H, timeout=300,
                  json={"items": [{"text": "Xin chào, đây là giọng thuyết minh thử nghiệm của OmniVoice."}]})
r.raise_for_status()
display(Audio(base64.b64decode(r.json()["audios"][0])))
""", hide=True),
    code("""
#@title 4. Mở đường hầm ra Internet → lấy URL dán vào .env
import re
try:
    tunnel.kill()
except NameError:
    pass
tlog = open("/content/tunnel.log", "w")
tunnel = subprocess.Popen(["/content/cloudflared", "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8000"],
                          stdout=tlog, stderr=subprocess.STDOUT)
URL = None
for _ in range(60):
    m = re.search(r"https://[a-z0-9-]+\\.trycloudflare\\.com", open("/content/tunnel.log").read())
    if m:
        URL = m.group(0)
        break
    time.sleep(1)
assert URL, "Không mở được tunnel:\\n" + open("/content/tunnel.log").read()[-2000:]
for _ in range(30):  # DNS của tunnel mới cần vài giây
    try:
        if requests.get(URL + "/health", headers=H, timeout=10).ok:
            break
    except Exception:
        pass
    time.sleep(2)
print(requests.get(URL + "/health", headers=H, timeout=10).json())
print("\\n" + "=" * 70)
print("Dán 3 dòng sau vào file .env của ytdub:\\n")
print(f"TTS_ENGINE=omnivoice\\nOMNIVOICE_URL={URL}\\nOMNIVOICE_TOKEN={TOKEN}")
print("\\nCách nhanh: dubAvid → tab Máy chủ → TTS → Google Colab → dán dòng dưới đây → Kết nối:\\n")
import urllib.parse as _up
print("dubavid://connect?" + _up.urlencode({"kind": "tts", "url": URL, "token": TOKEN}))
print("=" * 70)
""", hide=True),
    code("""
#@title 5. Giữ phiên + xem log (để ô này chạy; bấm ■ để dừng)
import time
seen = 0
while True:
    if server.poll() is not None:
        print("⚠️ Server đã dừng — chạy lại ô 3 và 4"); break
    lines = open("/content/server.log").read().splitlines()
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
(HERE / "omnivoice_colab.ipynb").write_text(json.dumps(nb, ensure_ascii=False, indent=1), "utf-8")
print("→", HERE / "omnivoice_colab.ipynb")
