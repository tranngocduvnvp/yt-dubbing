# ytdub — thuyết minh video YouTube Anh → Việt

Nhập link YouTube → lấy phụ đề tiếng Anh của chính YouTube → Qwen3.8-Flash gom câu + dịch → edge-tts đọc →
khớp từng câu vào đúng khung hình → xuất mp4 (tiếng gốc tự nhỏ đi khi có giọng thuyết minh).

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
3. **LLM (một lần gọi / lô ~50 mẩu, chạy song song)**: gom các mẩu liên tiếp thành câu hoàn chỉnh (phụ đề tự động
   không có dấu câu, dịch từng mẩu cụt sẽ rất dở), dịch kiểu văn nói, sửa lỗi nghe sai ("pfka" → Kafka), và giữ
   số âm tiết ≤ ngân sách = thời lượng × `--sps` (mặc định 4 âm tiết/giây — đo được của giọng HoaiMy ở tốc độ gốc). Mẩu nào LLM bỏ sót / gom sai thì dịch
   riêng lại.
4. **Slot** của mỗi câu = từ lúc nó bắt đầu tới lúc câu sau bắt đầu (được mượn khoảng lặng giữa hai câu).
5. **Khớp**: TTS ở +0% → đo độ dài thật (đã cắt lặng hai đầu).
   - dài hơn slot > 1.3 lần → nhờ LLM rút gọn (gom một lần gọi), TTS lại;
   - vẫn dài hơn slot → TTS lại với `rate=+X%` của edge-tts (tự nhiên hơn kéo nhanh audio), trần `--max-rate 35`.
6. **Đặt**: mỗi câu đặt đúng mốc bắt đầu; nếu câu trước còn đang nói thì lùi ngay sau nó, khoảng lặng kế tiếp
   kéo về đúng mốc.
7. **Trộn**: ffmpeg `sidechaincompress` — tiếng gốc tự nhỏ khi có giọng thuyết minh, giữ nhạc nền lúc không nói.

## Giọng OmniVoice (mượt hơn, chạy trên GPU Google Colab)

1. Mở [colab.research.google.com](https://colab.research.google.com) → *File → Upload notebook* → chọn
   `colab/omnivoice_colab.ipynb`.
2. *Runtime → Change runtime type → T4 GPU*, chọn giọng ở ô *Cấu hình*, rồi *Runtime → Run all*.
3. Ô cuối in ra `TTS_ENGINE=omnivoice`, `OMNIVOICE_URL=…`, `OMNIVOICE_TOKEN=…` → dán vào `.env`.
4. Chạy như cũ: `.venv/bin/ytdub URL` (hoặc thêm `--tts omnivoice` nếu không đặt `TTS_ENGINE`).

Khác edge-tts ở bước khớp: server trả trước độ dài đọc tự nhiên của từng câu (không tốn GPU) → câu tràn slot được
rút gọn bằng LLM rồi **ép đúng độ dài** (`duration` của OmniVoice, tối đa nhanh hơn `--max-rate` %) ngay lần sinh
đầu; câu vừa slot đọc tự nhiên. Audio cache ở `work/<id>/tts_cache/` theo giọng + câu.
Đo trên RTX 5060 Ti: video 10 phút (104 câu) sinh giọng ~2 phút, model chiếm ~6.3 GB VRAM; T4 chậm hơn.
Colab ngắt / sai token → ytdub báo một dòng `[lỗi] …`, Run all lại notebook rồi dán URL mới.
Sửa server (`colab/omnivoice_server.py`) xong thì `python colab/build_notebook.py` để cập nhật notebook.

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

Popup của extension:
- bật / tắt thuyết minh video đang xem;
- phụ đề: *Song ngữ* · *Việt* · *Anh* · *Tắt* (tắt thì hiện lại phụ đề gốc của YouTube nếu đang bật CC);
- tốc độ giọng thuyết minh 0.75×–1.5× (nút − / +, bước 0.05): áp ngay, không phải sinh lại giọng. Nhanh hơn → nói
  xong sớm hơn; chậm hơn → câu sau chờ câu trước nói xong, đoạn nói dồn có thể trễ sau hình tối đa ~3 s (quá thì bỏ
  câu đó, tới chỗ ngừng là khớp lại);
- mức nhỏ tiếng gốc khi có giọng Việt, âm lượng giọng Việt;
- **chi phí dịch**: tiền + token hôm nay và từ trước tới nay (USD, quy ra VNĐ), bấm mở bảng token vào / ra / số lượt
  gọi / lượt dùng cache của 7 ngày gần nhất. Mỗi lượt gọi LLM (cả `ytdub` offline lẫn `ytdub serve`) ghi một dòng vào
  `.cache/usage.jsonl`, tiền tính lúc gọi theo `LLM_PRICE_IN` / `LLM_PRICE_OUT` (USD / 1 triệu token, mặc định
  qwen3.8-flash Singapore $0.15 / $0.47); tỉ giá `USD_VND` (mặc định 26000). Đổi model → sửa giá trong `.env`.

Server chỉ nhận request từ extension (Origin `chrome-extension://`) hoặc công cụ trên máy, trang web lạ bị chặn 403.

Cách chạy: phụ đề YouTube có sẵn cho cả video → chia cửa sổ ~25 s (cửa sổ đầu ~12 s), 2 worker xử lý cửa sổ chứa chỗ
đang xem trước rồi các cửa sổ phía sau. Extension hỏi trạng thái mỗi 1.5 s, tải trước audio từng câu, phát đúng mốc
theo `video.currentTime` (dừng / tua / đổi tốc độ đều theo video); câu chưa có giọng → tạm dừng video tối đa 45 s.
Tua xa → cửa sổ ở chỗ mới được ưu tiên, chờ thêm vài giây. Quảng cáo → tạm ngưng. OmniVoice rớt giữa chừng → tự
chuyển edge-tts, nhãn báo trên video. Đo trên máy (RTX 5060 Ti): chờ lần đầu ~6 s.

**Xem lại không tốn gì:** mỗi đoạn làm xong được lưu ở `work/<id>/live/` (phụ đề gốc, câu dịch, wav từng câu; ~1.5 MB
mỗi phút video). Mở lại video → phần đã xem có ngay (~0.3 s), không gọi yt-dlp, LLM hay OmniVoice — Colab tắt
cũng xem được; chỉ đoạn chưa xem mới cần Colab. Đổi `--voice`, `--sps`, `--max-rate` → làm lại. Đổi giọng OmniVoice
trên Colab thì server không biết → xoá `work/<id>/live/` của video muốn làm lại. Đoạn phải tạm dùng edge-tts vì Colab
rớt thì không lưu (lần sau làm lại bằng OmniVoice).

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
