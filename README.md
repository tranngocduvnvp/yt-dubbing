# dubAvid — lồng tiếng mọi video (dubbing any video)

![logo](packaging/icon.png)

Ứng dụng desktop **dubAvid** (gói Python bên trong vẫn tên `ytdub`, lệnh `ytdub` / `ytdub serve` giữ nguyên).

Nhập link YouTube → lấy phụ đề tiếng Anh của chính YouTube → Qwen3.8-Flash gom câu + dịch → edge-tts đọc →
khớp từng câu vào đúng khung hình → xuất mp4 (tiếng gốc tự nhỏ đi khi có giọng thuyết minh).

## Ứng dụng desktop dubAvid (Windows / Ubuntu)

Một cửa sổ gồm: cài đặt API Qwen + OmniVoice, thư viện bản dịch các video đã xem (tìm, đọc song ngữ, bấm mốc giờ mở
YouTube, xuất SRT / TXT / Markdown, xoá), chi phí token, nhật ký. Ứng dụng chạy luôn server cho extension Chrome
(thay cho `ytdub serve`) → giữ ứng dụng mở trong lúc xem.

- **Ubuntu**: tải `dubavid-<ver>-linux-x86_64.tar.gz` → `tar xzf …` → `./dubavid/install.sh` → mở *dubAvid* trong menu.
  Chạy X11 mà báo thiếu thư viện: `sudo apt install libxcb-cursor0`.
- **Windows 10/11**: chạy `dubavid-<ver>-windows-setup.exe` (hoặc giải nén bản `.zip`, mở `dubavid.exe`). Cần WebView2
  (có sẵn trên Windows 10/11).
- Lần đầu: vào *Cài đặt* nhập API key, chọn giọng; *Extension Chrome* chỉ đường cài extension (thư mục kèm theo app).
- Cấu hình: `~/.config/ytdub/config.json` (Windows `%APPDATA%\ytdub`). Dữ liệu video: `~/.local/share/ytdub`
  (Windows `%LOCALAPPDATA%\ytdub`). Mở app lần đầu từ thư mục repo có `.env` → nhập `.env` và dùng luôn `work/` của repo.

Chạy từ mã nguồn: `uv pip install -p .venv -e ".[desktop]"` rồi `.venv/bin/ytdub-app` (`--browser` để mở giao diện
trong trình duyệt). Đóng gói: `pip install -e ".[desktop,build]"` rồi `python packaging/build.py` — PyInstaller
không build chéo, nên bản Windows build trên Windows; GitHub Actions `desktop-build` build cả hai (chạy tay hoặc đẩy tag
`v*` để ra Release).

## Cài đặt

```bash
uv venv -p 3.12 .venv && uv pip install -p .venv -e ".[dev]"   # hoặc: python -m venv .venv && pip install -e ".[dev]"
cp .env.example .env    # điền DASHSCOPE_API_KEY
```

Không cần cài ffmpeg: nếu máy không có, tool tự dùng bản ffmpeg tĩnh của `imageio-ffmpeg`.

## Dùng

```bash
.venv/bin/ytdub "https://www.youtube.com/watch?v=VIDEO_ID"                 # → out/VIDEO_ID.vi.mp4
.venv/bin/ytdub URL --until 60                                             # thử 60 giây đầu, rẻ + nhanh
.venv/bin/ytdub URL --voice vi-VN-NamMinhNeural --orig-volume 0.6
.venv/bin/ytdub URL --audio-only                                           # chỉ voice.wav + vi.srt
.venv/bin/ytdub URL --no-subs                                              # không đốt phụ đề song ngữ
```

Mặc định video ra có **phụ đề song ngữ đốt vào hình**: tiếng Việt ở trên (trắng, đậm, to hơn), tiếng Anh ở dưới
(xám nhạt). Font Noto Sans đi kèm trong `ytdub/fonts/` (OFL) nên máy nào cũng đủ dấu. Đốt phụ đề phải mã hoá lại
hình (x264): video 10 phút 720p thêm ~30 giây. File phụ đề nằm ở `work/<id>/bilingual.ass`.

Trong `work/<VIDEO_ID>/` có `segments.json` (từng câu: en, vi, slot, rate, độ trôi) và `vi.srt` để soi lỗi.
Chạy lại cùng video không tốn thêm tiền: kết quả LLM cache ở `.cache/llm/`, mp3 edge-tts cache ở `work/<id>/tts_cache/`.

## Cách khớp khung hình

1. **Phụ đề**: lấy json3 của YouTube (ưu tiên phụ đề người làm, sau đó phụ đề tự động `en-orig`). json3 của phụ
   đề tự động có mốc thời gian từng từ, không bị lặp chữ như vtt. Bỏ `[Music]`, `♪`…
2. **Mẩu**: cắt chuỗi từ thành mẩu ngắn (≤ 12 từ) ở chỗ người nói ngừng > 0.6 s hoặc ở dấu câu.
3. **Chia câu (LLM, lô ~60 mẩu chạy song song, chồng 8 mẩu hai đầu)**: phụ đề tự động không có dấu câu → LLM chỉ
   đánh dấu mẩu nào kết thúc một câu trọn ý (câu > ~15 s tách ở ranh giới mệnh đề; > 25 s code tự tách ở chỗ ngừng
   dài nhất). Đầu ra chỉ là danh sách id nên rẻ và nhanh (~2 s).
4. **Dịch theo câu (LLM, lô ~30 câu)**: mỗi câu trọn vẹn → một câu tiếng Việt văn nói, sửa lỗi nghe sai ("pfka" →
   Kafka), số âm tiết ≤ ngân sách của cả câu = thời lượng × `--sps` (mặc định 4 âm tiết/giây — đo được của giọng HoaiMy
   ở tốc độ gốc). Không cho đẩy nửa câu sang câu sau. Câu nào LLM bỏ sót thì dịch riêng lại.
5. **Slot** của mỗi câu = từ lúc nó bắt đầu tới lúc câu sau bắt đầu (được mượn khoảng lặng giữa hai câu).
6. **Khớp**: TTS ở +0% → đo độ dài thật (đã cắt lặng hai đầu).
   - dài hơn slot > 1.3 lần → nhờ LLM rút gọn (gom một lần gọi), TTS lại;
   - vẫn dài hơn slot → TTS lại với `rate=+X%` của edge-tts (tự nhiên hơn kéo nhanh audio), trần `--max-rate 35`.
7. **Đặt**: mỗi câu đặt đúng mốc bắt đầu; nếu câu trước còn đang nói thì lùi ngay sau nó, khoảng lặng kế tiếp
   kéo về đúng mốc.
8. **Trộn**: ffmpeg `sidechaincompress` — tiếng gốc tự nhỏ khi có giọng thuyết minh, giữ nhạc nền lúc không nói.

## Giọng OmniVoice (mượt hơn, chạy trên GPU Google Colab)

1. Mở [colab.research.google.com](https://colab.research.google.com) → *File → Upload notebook* → chọn
   `colab/omnivoice_colab.ipynb`.
2. *Runtime → Change runtime type → T4 GPU*, chọn giọng ở ô *Cấu hình*, rồi *Runtime → Run all*.
3. Ô cuối in ra `TTS_ENGINE=omnivoice`, `OMNIVOICE_URL=…`, `OMNIVOICE_TOKEN=…` → dán vào `.env`.
4. Chạy như cũ: `.venv/bin/ytdub URL` (hoặc thêm `--tts omnivoice` nếu không đặt `TTS_ENGINE`).

Khác edge-tts ở bước khớp: server trả trước độ dài đọc tự nhiên của từng câu (không tốn GPU) → câu tràn slot được
rút gọn bằng LLM rồi **ép đúng độ dài** (`duration` của OmniVoice, tối đa nhanh hơn `--max-rate` %) ngay lần sinh
đầu; câu ngắn hẳn so với slot thì **đọc chậm lại** (tối đa `--max-slow` %, mặc định 25, lấp tới ~90 % slot) cho đỡ
cảnh nói xong rồi im chờ hình. Audio cache ở `work/<id>/tts_cache/` theo giọng + câu.

**Tốc độ giọng tự đo:** OmniVoice bắt chước cả nhịp nói của giọng mẫu (giọng mẫu đọc nhanh → ~5–6 âm tiết/giây, không
phải 4.0 như HoaiMy). Không đặt `--sps` thì lúc khởi động ytdub sinh thật 6 câu mẫu (~5 s GPU), cắt lặng, đo âm tiết /
giây rồi dùng làm ngân sách dịch; lưu theo giọng ở `.cache/voice_sps.json` (đổi giọng mẫu → tự đo lại). LLM được giao
khoảng âm tiết `[85 %, 100 %]` của ngân sách thay vì chỉ một mức trần (trước đây nó chỉ dùng ~60 %, giọng xong sớm 2–3 s).
Đo trên RTX 5060 Ti: video 10 phút (104 câu) sinh giọng ~2 phút, model chiếm ~6.3 GB VRAM; T4 chậm hơn.
Colab ngắt / sai token → ytdub báo một dòng `[lỗi] …`, Run all lại notebook rồi dán URL mới.
Sửa server (`colab/omnivoice_server.py`) xong thì `python colab/build_notebook.py` để cập nhật notebook.

## Whisper trên Google Colab (video không có phụ đề, máy không có GPU)

1. Mở `colab/whisper_colab.ipynb` trên Colab → *Runtime → Change runtime type → T4 GPU* → *Run all*.
2. Ô cuối in ra địa chỉ `https://….trycloudflare.com` + token → ứng dụng ytdub → *Cài đặt → Whisper* → dán → *Kiểm tra
   Whisper* → *Lưu*.

Âm thanh gửi lên dạng Opus 32 kbps (~0.25 MB / phút). Server nhận việc rồi trả mã ngay, ứng dụng hỏi lại mỗi 3 s
(`POST /jobs`, `GET /jobs/<id>`) — Cloudflare Tunnel cắt request quá 100 s. Sửa `asr/whisper_server.py` xong thì
`python colab/build_whisper_notebook.py` để cập nhật notebook.

## Thuyết minh trực tiếp trên YouTube (extension Chrome)

Không cần tải video: mở youtube.com như bình thường, giọng Việt + phụ đề song ngữ phát kèm video.

1. Bật server OmniVoice trên Colab như mục trên (`.env` có `OMNIVOICE_URL`, `OMNIVOICE_TOKEN`).
2. Chạy server cục bộ, để terminal mở suốt lúc xem:
   ```bash
   .venv/bin/ytdub serve            # http://127.0.0.1:8777 · mặc định giọng OmniVoice nếu .env có OMNIVOICE_URL
   .venv/bin/ytdub serve --tts edge # không có Colab
   ```
3. Cài extension (một lần): Chrome → `chrome://extensions` → bật *Developer mode* → *Load unpacked* → chọn thư mục
   `extension/` của repo. Ghim icon ytdub lên thanh công cụ.
4. Mở video YouTube có phụ đề tiếng Anh (tự động cũng được). **Mặc định xem bản gốc**, extension không gọi server.
   Muốn thuyết minh video nào thì bấm nút **TM** trên thanh điều khiển của player (cạnh nút CC) hoặc nút *Thuyết minh
   video này* trong popup. Lần đầu video dừng vài giây (nhãn ⏳ góc trái) rồi tự chạy tiếp; từ đó server dịch + sinh
   giọng đi trước chỗ đang xem (~2 phút). Video đã bật được nhớ (gạch đỏ dưới TM) → mở lại tự thuyết minh; bấm TM lần
   nữa để tắt và quên video đó.

Giọng Việt phát bằng Web Audio (một AudioContext mở suốt phiên), không dùng thẻ `<audio>`: Chrome coi thẻ `<audio>`
là trình phát media thứ hai trong tab → mỗi đầu / cuối câu báo lại MPRIS cho desktop (`mpris:length` nhảy 0 ↔ độ dài
video) → trên GNOME, gnome-shell (cũng là compositor) vẽ lại bảng media → khung hình video khựng một nhịp.

Popup của extension:
- bật / tắt thuyết minh video đang xem;
- phụ đề: *Song ngữ* · *Việt* · *Anh* · *Tắt* (tắt thì hiện lại phụ đề gốc của YouTube nếu đang bật CC);
- tốc độ giọng thuyết minh 0.75×–1.5× (nút − / +, bước 0.05): áp từ câu kế tiếp, server kéo dãn giữ cao độ (ffmpeg
  `atempo`, cache), không phải sinh lại giọng. Nhanh hơn → nói
  xong sớm hơn; chậm hơn → câu sau chờ câu trước nói xong, đoạn nói dồn có thể trễ sau hình tối đa ~3 s (quá thì bỏ
  câu đó, tới chỗ ngừng là khớp lại);
- âm lượng tiếng gốc khi bật thuyết minh (giữ cố định suốt video, cả giữa các câu), âm lượng giọng Việt;
- **chi phí dịch**: tiền + token hôm nay và từ trước tới nay (USD, quy ra VNĐ), bấm mở bảng token vào / ra / số lượt
  gọi / lượt dùng cache của 7 ngày gần nhất. Mỗi lượt gọi LLM (cả `ytdub` offline lẫn `ytdub serve`) ghi một dòng vào
  `.cache/usage.jsonl`, tiền tính lúc gọi theo `LLM_PRICE_IN` / `LLM_PRICE_OUT` (USD / 1 triệu token, mặc định
  qwen3.8-flash Singapore $0.15 / $0.47); tỉ giá `USD_VND` (mặc định 26000). Đổi model → sửa giá trong `.env`.

Server chỉ nhận request từ extension (Origin `chrome-extension://`) hoặc công cụ trên máy, trang web lạ bị chặn 403.

Cách chạy: phụ đề YouTube có sẵn cho cả video → chia câu cho cả video (bước 3 ở trên, ~2 s) → chia cửa sổ ~25 s
(cửa sổ đầu ~12 s), **chỉ cắt ở chỗ hết câu** nên không câu nào bị xé đôi giữa hai cửa sổ; 2 worker xử lý cửa sổ chứa chỗ
đang xem trước rồi các cửa sổ phía sau **tới 5 phút phía trước, kể cả lúc pause** (`ytdub serve --lookahead N`
đổi số giây, `--lookahead 0` = làm hết video; đóng tab > 2 phút thì server thôi làm trước). Extension hỏi trạng thái mỗi 1.5 s, tải trước audio từng câu, phát đúng mốc
theo `video.currentTime` (dừng / tua / đổi tốc độ đều theo video); câu chưa có giọng → tạm dừng video tối đa 45 s.
Tua xa → cửa sổ ở chỗ mới được ưu tiên, chờ thêm vài giây. Quảng cáo → tạm ngưng. OmniVoice rớt giữa chừng → tự
chuyển edge-tts, nhãn báo trên video. Đo trên máy (RTX 5060 Ti): chờ lần đầu ~6 s.

**Xem lại không tốn gì:** mỗi đoạn làm xong được lưu ở `work/<id>/live/` (phụ đề gốc, câu dịch, wav từng câu; ~1.5 MB
mỗi phút video). Mở lại video → phần đã xem có ngay (~0.3 s), không gọi yt-dlp, LLM hay OmniVoice — Colab tắt
cũng xem được; chỉ đoạn chưa xem mới cần Colab. Đổi `--voice`, `--sps`, `--max-rate` → làm lại. Đổi giọng OmniVoice
trên Colab thì server không biết → xoá `work/<id>/live/` của video muốn làm lại. Đoạn phải tạm dùng edge-tts vì Colab
rớt thì không lưu (lần sau làm lại bằng OmniVoice).

**Phụ đề lấy trong Chrome, không phải trên server:** khi bật TM, extension lấy phụ đề tiếng Anh ngay trong trang
YouTube (IP + phiên YouTube của người xem: bắt link `/api/timedtext` kèm token `pot` mà player tự gọi, chưa có thì bật CC
một thoáng) rồi gửi lên server (`POST /api/captions`). Server không phải gọi YouTube → đặt trên VPS không bị chặn
"Sign in to confirm you're not a bot". Extension không gửi được trong 20 s (video không có phụ đề Anh, extension bản
cũ…) thì server mới tự dùng yt-dlp.

## Chạy server trên VPS

Server chế độ trực tiếp chỉ gọi LLM + OmniVoice, không gọi YouTube (phụ đề do extension gửi lên) → VPS nào cũng được,
không cần GPU (~300 MB RAM). Chế độ offline `ytdub URL` vẫn tải video bằng yt-dlp → chạy ở máy nhà.

1. Cài như mục *Cài đặt* (Ubuntu: `curl -LsSf https://astral.sh/uv/install.sh | sh` rồi `uv venv` …), không cần GPU.
2. `.env` trên VPS: `DASHSCOPE_API_KEY`, `OMNIVOICE_URL` + `OMNIVOICE_TOKEN` (OmniVoice ở máy nhà expose qua
   Cloudflare), và **`YTDUB_TOKEN`** — bắt buộc khi server mở ra internet, không thì ai biết URL cũng tiêu tiền API
   dịch của bạn:
   ```bash
   python3 -c "import secrets; print('YTDUB_TOKEN=' + secrets.token_urlsafe(24))" >> .env
   ```
3. HTTPS phía trước server (token không được đi qua http trần). Chọn một:
   - Cloudflare Tunnel trên VPS (không cần mở cổng): `cloudflared tunnel --url http://127.0.0.1:8777` (URL đổi mỗi
     lần chạy lại — dùng *named tunnel* + tên miền của bạn để URL cố định);
   - có tên miền trỏ về VPS: `caddy reverse-proxy --from ytdub.ten-mien.com --to 127.0.0.1:8777` (tự cấp HTTPS).
4. Chạy nền bằng systemd (`/etc/systemd/system/ytdub.service`, sửa đường dẫn + user):
   ```ini
   [Unit]
   Description=ytdub serve
   After=network-online.target

   [Service]
   User=ubuntu
   WorkingDirectory=/home/ubuntu/yt-thuyetminh
   ExecStart=/home/ubuntu/yt-thuyetminh/.venv/bin/ytdub serve --port 8777
   Restart=always

   [Install]
   WantedBy=multi-user.target
   ```
   `sudo systemctl enable --now ytdub` · log: `journalctl -u ytdub -f`. Server nghe ở 127.0.0.1, ra ngoài qua
   tunnel / Caddy; muốn nghe thẳng cổng VPS thì `--host 0.0.0.0` (server từ chối chạy nếu thiếu `YTDUB_TOKEN`).
5. Extension → popup → *Server*: dán địa chỉ `https://…` + token → *Lưu & kiểm tra* → Chrome hỏi quyền gọi tới địa
   chỉ đó → *Cho phép*. Dòng trạng thái báo `✅ Server ytdub đang chạy`. Cache bản dịch / giọng và thống kê token nằm
   trên VPS (`work/`, `.cache/`).

## Tinh chỉnh

| Triệu chứng (xem log `[fit]` / segments.json) | Chỉnh |
|---|---|
| Nhiều câu bị tăng tốc / trôi | giảm `--sps` (vd 3.6) để LLM dịch gọn hơn ngay từ đầu |
| Giọng thuyết minh lúc nào cũng chậm, nhiều khoảng lặng | tăng `--sps` (vd 4.5) |
| Tiếng gốc vẫn lấn giọng thuyết minh | `--orig-volume 0.5` |
| Model khác / endpoint khác (OpenRouter, vLLM…) | `LLM_MODEL`, `LLM_BASE_URL`, `LLM_EXTRA_BODY` trong `.env` |

## Test

```bash
.venv/bin/pytest -q
```
