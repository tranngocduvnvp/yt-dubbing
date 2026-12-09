from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from .omnivoice import OmniVoiceError
from .pipeline import Options, dub, log
from .translate import Translator
from .usage import UsageLog

DEFAULT_BASE_URL = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"


def make_translator() -> Translator:
    api_key = os.getenv("LLM_API_KEY") or os.getenv("DASHSCOPE_API_KEY")
    if not api_key:
        sys.exit("Thiếu API key: đặt DASHSCOPE_API_KEY (hoặc LLM_API_KEY) trong .env")
    # enable_thinking chỉ DashScope (Qwen) nhận; nhà cung cấp khác (OpenAI, Groq, Gemini…) mặc định không gửi gì
    dashscope = "dashscope" in os.getenv("LLM_BASE_URL", DEFAULT_BASE_URL)
    extra = os.getenv("LLM_EXTRA_BODY", '{"enable_thinking": false}' if dashscope else "")
    model = os.getenv("LLM_MODEL", "qwen3.8-flash")
    return Translator(
        model=model,
        base_url=os.getenv("LLM_BASE_URL", DEFAULT_BASE_URL),
        api_key=api_key,
        extra_body=json.loads(extra) if extra.strip() else None,
        cache_dir=Path(os.getenv("LLM_CACHE_DIR", ".cache/llm")),
        concurrency=int(os.getenv("LLM_CONCURRENCY", "4")),
        # giá mặc định: qwen3.8-flash, Model Studio quốc tế (Singapore), USD / 1 triệu token
        usage_log=UsageLog(
            Path(os.getenv("LLM_USAGE_FILE", ".cache/usage.jsonl")),
            model,
            price_in=float(os.getenv("LLM_PRICE_IN", "0.15")),
            price_out=float(os.getenv("LLM_PRICE_OUT", "0.47")),
        ),
    )


def resolve_sps(o: Options, given: float | None) -> None:
    """--sps không đặt → giọng OmniVoice: đo tốc độ đọc thật của giọng (lưu theo giọng ở .cache/voice_sps.json);
    edge-tts: 4.0 (đo của HoaiMy). Đo không được (OmniVoice chưa chạy) → 4.0."""
    if given is not None:
        o.sps = given
        return
    o.sps = 4.0
    if o.tts != "omnivoice":
        return
    from .pipeline import omni_voice_sps

    try:
        o.sps = asyncio.run(omni_voice_sps(o, Path(".cache/voice_sps.json")))
        log(f"[tts] giọng OmniVoice đọc {o.sps} âm tiết/giây → ngân sách dịch theo tốc độ này")
    except Exception as e:  # OmniVoice chưa bật / sai token
        log(f"[tts] chưa đo được tốc độ giọng OmniVoice ({str(e)[:120]}) → tạm dùng 4.0 âm tiết/giây")


def serve_main(argv: list[str]) -> None:
    """ytdub serve — server cục bộ cho extension Chrome (thuyết minh trực tiếp khi xem YouTube)."""
    from .live import serve

    omni_url = os.getenv("OMNIVOICE_URL", "")
    p = argparse.ArgumentParser(prog="ytdub serve", description="Thuyết minh trực tiếp trên youtube.com (extension)")
    p.add_argument("--tts", choices=["edge", "omnivoice"], default="omnivoice" if omni_url else "edge",
                   help="mặc định omnivoice nếu .env có OMNIVOICE_URL, không thì edge")
    p.add_argument("--voice", default="vi-VN-HoaiMyNeural", help="(edge) giọng edge-tts")
    p.add_argument("--sps", type=float, default=None,
                   help="âm tiết/giây của giọng (mặc định: đo tự động giọng OmniVoice; edge-tts 4.0)")
    p.add_argument("--max-rate", type=int, default=35)
    p.add_argument("--max-slow", type=int, default=25,
                   help="(OmniVoice) câu ngắn hơn câu gốc → đọc chậm lại tối đa N%% để lấp thời lượng (0 = tắt)")
    p.add_argument("--port", type=int, default=8777)
    p.add_argument("--lookahead", type=float, default=300,
                   help="dịch + sinh giọng trước tối đa N giây so với chỗ đang xem, kể cả lúc pause "
                        "(mặc định 300 = 5 phút; 0 = tới hết video)")
    p.add_argument("--host", default="127.0.0.1", help="0.0.0.0 khi chạy trên VPS (bắt buộc kèm YTDUB_TOKEN)")
    a = p.parse_args(argv)
    token = os.getenv("YTDUB_TOKEN", "")
    if a.host not in ("127.0.0.1", "localhost", "::1") and len(token) < 16:
        sys.exit("Mở server ra ngoài máy (--host) thì phải đặt YTDUB_TOKEN (≥ 16 ký tự) trong .env — tạo bằng: "
                 "python -c \"import secrets; print(secrets.token_urlsafe(24))\"")
    if a.tts == "omnivoice" and not omni_url:
        sys.exit("Thiếu OMNIVOICE_URL: chạy notebook colab/omnivoice_colab.ipynb rồi dán URL + token nó in ra vào .env")
    o = Options(voice=a.voice, max_rate=a.max_rate, max_slow=a.max_slow, tts=a.tts, omni_url=omni_url,
                omni_token=os.getenv("OMNIVOICE_TOKEN", ""))
    resolve_sps(o, a.sps)
    serve(make_translator(), o, host=a.host, port=a.port, token=token, lookahead=a.lookahead)


def main() -> None:
    load_dotenv()
    if sys.argv[1:2] == ["serve"]:
        serve_main(sys.argv[2:])
        return
    p = argparse.ArgumentParser(prog="ytdub", description="Thuyết minh video YouTube Anh → Việt (ytdub serve: "
                                "thuyết minh trực tiếp trên youtube.com qua extension Chrome)")
    p.add_argument("url")
    p.add_argument("-o", "--out", type=Path, help="file mp4 đầu ra (mặc định out/<video_id>.vi.mp4)")
    p.add_argument("--workdir", type=Path, help="thư mục trung gian (mặc định work/<video_id>)")
    p.add_argument("--tts", choices=["edge", "omnivoice"], default=os.getenv("TTS_ENGINE", "edge"),
                   help="edge = edge-tts miễn phí; omnivoice = server OmniVoice (Colab GPU, OMNIVOICE_URL)")
    p.add_argument("--voice", default="vi-VN-HoaiMyNeural", help="(edge) vi-VN-HoaiMyNeural (nữ) | vi-VN-NamMinhNeural (nam)")
    p.add_argument("--sps", type=float, default=None,
                   help="âm tiết/giây của giọng (mặc định: đo tự động giọng OmniVoice; edge-tts 4.0)")
    p.add_argument("--max-rate", type=int, default=35, help="trần tăng tốc edge-tts (%%)")
    p.add_argument("--max-slow", type=int, default=25,
                   help="(OmniVoice) câu ngắn hơn câu gốc → đọc chậm lại tối đa N%% để lấp thời lượng (0 = tắt)")
    p.add_argument("--until", type=float, help="chỉ làm N giây đầu (thử nhanh)")
    p.add_argument("--max-height", type=int, default=720)
    p.add_argument("--orig-volume", type=float, default=1.0, help="âm lượng tiếng gốc (0 = tắt hẳn)")
    p.add_argument("--voice-volume", type=float, default=1.0)
    p.add_argument("--no-duck", action="store_true", help="không tự giảm tiếng gốc khi có giọng thuyết minh")
    p.add_argument("--no-subs", action="store_true", help="không đốt phụ đề song ngữ (nhanh hơn: không mã hoá lại hình)")
    p.add_argument("--audio-only", action="store_true", help="chỉ xuất voice.wav + vi.srt, không tải / ghép video")
    a = p.parse_args()

    omni_url = os.getenv("OMNIVOICE_URL", "")
    if a.tts == "omnivoice" and not omni_url:
        sys.exit("Thiếu OMNIVOICE_URL: chạy notebook colab/omnivoice_colab.ipynb rồi dán URL + token nó in ra vào .env")

    from .subs import extract_info  # lấy id để đặt tên thư mục

    log("[subs] đọc thông tin video…")
    info = extract_info(a.url)
    vid = info.get("id", "video")
    workdir = a.workdir or Path("work") / vid
    out = a.out or Path("out") / f"{vid}.vi.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)

    translator = make_translator()
    o = Options(
        voice=a.voice,
        max_rate=a.max_rate,
        max_slow=a.max_slow,
        until=a.until,
        max_height=a.max_height,
        orig_volume=a.orig_volume,
        voice_volume=a.voice_volume,
        duck=not a.no_duck,
        video=not a.audio_only,
        subs=not a.no_subs,
        tts=a.tts,
        omni_url=omni_url,
        omni_token=os.getenv("OMNIVOICE_TOKEN", ""),
    )
    resolve_sps(o, a.sps)
    try:
        result = asyncio.run(dub(a.url, out, workdir, translator, o, info))
    except OmniVoiceError as e:
        sys.exit(f"[lỗi] {e}")
    log(f"[xong] {result}  (debug: {workdir}/segments.json, {workdir}/vi.srt)")


if __name__ == "__main__":
    main()
