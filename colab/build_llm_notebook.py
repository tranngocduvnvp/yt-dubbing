"""Sinh colab/llm_colab.ipynb (LLM dịch chạy trên GPU Colab qua Ollama) từ llm_proxy.py — sửa proxy xong chạy lại:
python colab/build_llm_notebook.py"""

import json
from pathlib import Path

HERE = Path(__file__).parent
PROXY = (HERE.parent / "ytdub" / "llm_proxy.py").read_text("utf-8")


def md(src: str) -> dict:
    return {"cell_type": "markdown", "metadata": {}, "source": src.strip("\n")}


def code(src: str, hide: bool = False) -> dict:
    meta = {"cellView": "form"} if hide else {}
    return {"cell_type": "code", "metadata": meta, "execution_count": None, "outputs": [], "source": src.strip("\n")}


cells = [
    md("""
# 🧠 LLM dịch chạy trên Colab cho dubAvid (thay cho API trả tiền)

Chạy một model mở trên GPU T4 miễn phí của Colab bằng **Ollama** (cài ~1 phút), mở ra Internet qua Cloudflare Tunnel
kèm token. Ứng dụng dubAvid gọi tới như một nhà cung cấp API tương thích OpenAI.

**Cách dùng:**
1. Menu **Runtime → Change runtime type → T4 GPU** → Save.
2. Chọn model ở ô *Cấu hình* (mặc định `qwen3.5:9b`).
3. Menu **Runtime → Run all** (Ctrl+F9). Chờ ~3–5 phút (cài Ollama + tải model 7–8 GB).
4. Ô cuối in ra **Base URL**, **token**, **model** → dubAvid → **Cài đặt → Mô hình dịch** → *Nhà cung cấp:
   Colab / máy riêng* → dán 3 thứ đó → *Kiểm tra kết nối* → *Lưu*. Đặt *Số lượt gọi LLM song song* = **2**.

Giữ tab này mở trong lúc dịch. Colab miễn phí tự ngắt sau một thời gian → *Run all* lại, địa chỉ sẽ đổi.

Chạy chung một phiên với OmniVoice / Whisper được nhưng T4 chỉ 15 GB: model 9B (~8 GB) + OmniVoice (~6 GB) là sát
giới hạn — nên chạy LLM ở phiên Colab riêng (tài khoản Google khác) hoặc chọn `qwen3.5:4b`.
"""),
    code("""
#@title ⚙ Cấu hình
MODEL = "qwen3.5:9b"  #@param ["qwen3.5:9b", "gemma4:12b", "qwen3.5:4b", "gemma4:e4b"]
#@markdown - **qwen3.5:9b** (6.6 GB, khuyên dùng): Qwen mạnh tiếng Trung + tiếng Việt, vừa T4, đủ nhanh
#@markdown - **gemma4:12b** (7.7 GB): câu tiếng Việt tự nhiên, chậm hơn ~30 %
#@markdown - **qwen3.5:4b** (3.3 GB): nhanh gấp đôi, dịch kém hơn — dùng khi chung GPU với OmniVoice
#@markdown - **gemma4:e4b** (6.6 GB): nhỏ của Gemma 4
MODEL_KHAC = ""  #@param {type:"string"}
#@markdown Tên model Ollama khác (để trống = dùng ô trên). Xem ở ollama.com/library.
NUM_CTX = 16384  #@param [8192, 16384, 32768] {type:"raw"}
#@markdown Cửa sổ ngữ cảnh — 16384 đủ cho lô 30 câu; lớn hơn tốn VRAM.
TOKEN = ""  #@param {type:"string"}
#@markdown Để trống = tự sinh token ngẫu nhiên.
""", hide=True),
    code("""
#@title 1. Kiểm tra GPU + cài Ollama
import subprocess, sys, os, time
gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"], capture_output=True, text=True)
assert gpu.returncode == 0, "Chưa bật GPU: Runtime → Change runtime type → T4 GPU, rồi Run all lại."
print("GPU:", gpu.stdout.strip())
import shutil
subprocess.run("apt-get -qq update && apt-get -qq install -y zstd pciutils lshw", shell=True,
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def find_ollama():
    return shutil.which("ollama") or next((p for p in ("/usr/local/bin/ollama", "/usr/bin/ollama") if os.path.exists(p)), None)


if not find_ollama():  # cách 1: script cài chính thức
    r = subprocess.run("curl -fsSL https://ollama.com/install.sh | sh", shell=True, capture_output=True, text=True)
    if not find_ollama():
        print("Script cài lỗi, thử tải thẳng bản Linux…\\n", (r.stdout + r.stderr)[-1500:])
if not find_ollama():  # cách 2: tải thẳng gói .tar.zst, giải nén bằng Python (không cần lệnh zstd của hệ thống)
    import tarfile
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "zstandard"], check=True)
    import zstandard
    subprocess.run("curl -fL --retry 3 -o /tmp/ollama.tar.zst https://ollama.com/download/ollama-linux-amd64.tar.zst",
                   shell=True, check=True)
    with open("/tmp/ollama.tar.zst", "rb") as f, zstandard.ZstdDecompressor().stream_reader(f) as zr:
        tarfile.open(fileobj=zr, mode="r|").extractall("/usr/local")
    os.chmod("/usr/local/bin/ollama", 0o755)
OLLAMA = find_ollama()
assert OLLAMA, "Không cài được Ollama — xem lỗi ở trên, chạy lại ô này"
print(subprocess.run([OLLAMA, "--version"], capture_output=True, text=True).stdout.strip() or OLLAMA)
!test -f /content/cloudflared || wget -q -O /content/cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 && chmod +x /content/cloudflared
print("✅ Cài xong")
""", hide=True),
    code("%%writefile /content/llm_proxy.py\n" + PROXY),
    code("""
#@title 2. Chạy Ollama + tải model (lần đầu ~2–4 phút)
import requests
MODEL_ID = MODEL_KHAC.strip() or MODEL
try:
    ollama_proc.kill()
except NameError:
    pass
env = dict(os.environ, OLLAMA_HOST="127.0.0.1:11434", OLLAMA_KEEP_ALIVE="-1", OLLAMA_NUM_PARALLEL="2",
           OLLAMA_CONTEXT_LENGTH=str(NUM_CTX), OLLAMA_FLASH_ATTENTION="1")
ollama_proc = subprocess.Popen([OLLAMA, "serve"], stdout=open("/content/ollama.log", "w"), stderr=subprocess.STDOUT,
                               env=env)
for _ in range(60):
    try:
        if requests.get("http://127.0.0.1:11434/api/version", timeout=2).ok:
            break
    except Exception:
        time.sleep(1)
print("Ollama", requests.get("http://127.0.0.1:11434/api/version").json()["version"])
print(f"Tải {MODEL_ID}…")
!{OLLAMA} pull {MODEL_ID} 2>&1 | tr '\\r' '\\n' | grep -E "success|error|pulling manifest" | tail -3

# nạp model vào GPU + dịch thử (tắt chế độ suy nghĩ)
t0 = time.time()
payload = {"model": MODEL_ID, "stream": False, "think": False, "format": "json", "keep_alive": -1,
           "options": {"num_ctx": NUM_CTX, "temperature": 0.3},
           "messages": [{"role": "system", "content": 'Dịch sang tiếng Việt văn nói. Chỉ trả JSON {"vi": "..."}'},
                        {"role": "user", "content": '{"zh": "今天我们来看看，这座房子是怎样从地基一直建到屋顶的。"}'}]}
r = requests.post("http://127.0.0.1:11434/api/chat", timeout=600, json=payload)
if r.status_code == 400 and "think" in r.text:  # model không có chế độ suy nghĩ → bỏ tham số
    payload.pop("think")
    r = requests.post("http://127.0.0.1:11434/api/chat", timeout=600, json=payload)
assert r.ok, r.text[-1000:]
res = r.json()
print(f"✅ Dịch thử sau {time.time() - t0:.0f}s ({res.get('eval_count', 0)} token, "
      f"{res.get('eval_count', 0) / max(res.get('eval_duration', 1) / 1e9, 1e-3):.0f} token/s):")
print("  ", res["message"]["content"])
!nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader
""", hide=True),
    code("""
#@title 3. Chạy cổng API có token + mở đường hầm ra Internet
import re, secrets
TOKEN = TOKEN.strip() or secrets.token_urlsafe(18)
H = {"Authorization": f"Bearer {TOKEN}"}
for name in ("llm_proxy", "llm_tunnel"):
    try:
        globals()[name].kill()
    except KeyError:
        pass
llm_proxy = subprocess.Popen([sys.executable, "/content/llm_proxy.py", "--port", "8040", "--model", MODEL_ID,
                              "--token", TOKEN, "--num-ctx", str(NUM_CTX)],
                             stdout=open("/content/llm_proxy.log", "w"), stderr=subprocess.STDOUT)
for _ in range(30):
    try:
        if requests.get("http://127.0.0.1:8040/health", headers=H, timeout=2).ok:
            break
    except Exception:
        time.sleep(1)
tlog = open("/content/llm_tunnel.log", "w")
llm_tunnel = subprocess.Popen(["/content/cloudflared", "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8040"],
                              stdout=tlog, stderr=subprocess.STDOUT)
URL = None
for _ in range(60):
    m = re.search(r"https://[a-z0-9-]+\\.trycloudflare\\.com", open("/content/llm_tunnel.log").read())
    if m:
        URL = m.group(0)
        break
    time.sleep(1)
assert URL, "Không mở được tunnel:\\n" + open("/content/llm_tunnel.log").read()[-2000:]
for _ in range(30):  # DNS của tunnel mới cần vài giây
    try:
        if requests.get(URL + "/health", headers=H, timeout=10).ok:
            break
    except Exception:
        pass
    time.sleep(2)
print(requests.get(URL + "/health", headers=H, timeout=10).json())
print("\\n" + "=" * 70)
print("dubAvid → Cài đặt → Mô hình dịch → Nhà cung cấp: Colab / máy riêng\\n")
print(f"  Base URL:  {URL}/v1")
print(f"  API key:   {TOKEN}")
print(f"  Model:     {MODEL_ID}")
print("\\nCách nhanh: dubAvid → tab Máy chủ → LLM → Google Colab → dán dòng dưới đây → Kết nối:\\n")
import urllib.parse as _up
print("dubavid://connect?" + _up.urlencode({"kind": "llm", "url": URL + "/v1", "token": TOKEN, "model": MODEL_ID}))
print("\\n  Ứng dụng → Cài đặt → Ứng dụng → Số lượt gọi LLM song song: 2")
print("=" * 70)
""", hide=True),
    code("""
#@title 4. Giữ phiên + xem log (để ô này chạy; bấm ■ để dừng)
seen = 0
while True:
    if ollama_proc.poll() is not None:
        print("⚠ Ollama đã dừng — chạy lại ô 2 và 3"); break
    if llm_proxy.poll() is not None or llm_tunnel.poll() is not None:
        print("⚠ Cổng API / tunnel đã dừng — chạy lại ô 3 (địa chỉ sẽ đổi)"); break
    lines = open("/content/llm_proxy.log").read().splitlines()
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
(HERE / "llm_colab.ipynb").write_text(json.dumps(nb, ensure_ascii=False, indent=1), "utf-8")
print("→", HERE / "llm_colab.ipynb")
