"""Cấu hình ứng dụng desktop: một file JSON trong thư mục cấu hình của người dùng.

Linux: ~/.config/ytdub/config.json · Windows: %APPDATA%\\ytdub\\config.json · macOS: ~/Library/Application Support/ytdub.
Dữ liệu (work/ = phụ đề, bản dịch, giọng đã sinh; .cache/ = cache LLM, sổ token) nằm ở `data_dir`, mặc định
~/.local/share/ytdub (Linux) hoặc %LOCALAPPDATA%\\ytdub (Windows). Lần đầu mở từ thư mục repo có sẵn .env → nhập .env
và dùng luôn thư mục đó làm `data_dir` (giữ nguyên các video đã thuyết minh).
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from dotenv import dotenv_values

from .. import providers
from ..pipeline import Options
from ..translate import Translator
from ..usage import UsageLog

BASE_URLS = {
    "intl": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",  # Singapore (quốc tế)
    "cn": "https://dashscope.aliyuncs.com/compatible-mode/v1",  # Trung Quốc đại lục
}


def config_dir() -> Path:
    if os.getenv("YTDUB_CONFIG_DIR"):
        return Path(os.environ["YTDUB_CONFIG_DIR"])
    if sys.platform == "win32":
        return Path(os.getenv("APPDATA") or Path.home() / "AppData/Roaming") / "ytdub"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/ytdub"
    return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "ytdub"


def default_data_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData/Local") / "ytdub"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/ytdub"
    return Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share") / "ytdub"


@dataclass
class AppConfig:
    # LLM dịch: nhà cung cấp bất kỳ có API tương thích OpenAI (Qwen, OpenAI, Gemini, Groq, DeepSeek, OpenRouter, Ollama…)
    provider: str = ""  # mã trong ytdub/providers.py; trống = đoán từ base_url (cấu hình cũ)
    api_key: str = ""
    base_url: str = BASE_URLS["intl"]
    model: str = "qwen3.8-flash"
    thinking: bool = False  # bật chế độ suy nghĩ (chậm + đắt hơn); tắt = gửi {"enable_thinking": false}
    concurrency: int = 4
    price_in: float = 0.15  # USD / 1 triệu token
    price_out: float = 0.47
    usd_vnd: float = 26000
    # giọng đọc
    tts: str = "edge"  # edge | omnivoice
    voice: str = "vi-VN-HoaiMyNeural"
    omni_url: str = ""
    omni_token: str = ""
    sps: float = 0.0  # 0 = tự động (OmniVoice: đo giọng; edge: 4.0)
    max_rate: int = 35
    max_slow: int = 25
    lookahead: float = 300
    # Whisper (asr/run.sh) — nghe video không có phụ đề (TikTok, Douyin, video tiếng Trung…)
    asr_url: str = "http://127.0.0.1:8030"
    asr_token: str = ""
    cookies_browser: str = ""  # Douyin bắt có cookie: chrome / edge / firefox / brave / chromium (yt-dlp tự đọc)
    # server cho extension
    port: int = 8777
    data_dir: str = ""
    # lựa chọn xuất video lần trước (phụ đề, cỡ chữ, chất lượng, âm lượng…) — mở lại giữ nguyên
    export: dict = field(default_factory=dict)
    # tab Máy chủ: mỗi dịch vụ chạy ở đâu (llm/stt/tts → local | colab) + lựa chọn lần trước (model, giọng)
    servers: dict = field(default_factory=dict)
    server_opts: dict = field(default_factory=dict)

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir or default_data_dir()).expanduser()

    def options(self) -> Options:
        return Options(voice=self.voice, max_rate=self.max_rate, max_slow=self.max_slow, tts=self.tts,
                       omni_url=self.omni_url, omni_token=self.omni_token, sps=self.sps or 4.0)

    @property
    def needs_key(self) -> bool:
        return not providers.PROVIDERS.get(self.provider or providers.detect(self.base_url), {}).get("no_key")

    @property
    def llm_ready(self) -> bool:
        return bool(self.base_url and self.model and (self.api_key or not self.needs_key))

    def translator(self) -> Translator | None:
        if not self.llm_ready:
            return None
        root = self.data_path
        return Translator(
            model=self.model,
            base_url=self.base_url,
            api_key=self.api_key or "none",  # Ollama không cần key nhưng thư viện openai bắt có chuỗi
            extra_body=providers.extra_body(self.base_url, self.thinking),
            cache_dir=root / ".cache/llm",
            concurrency=max(1, self.concurrency),
            usage_log=UsageLog(root / ".cache/usage.jsonl", self.model, self.price_in, self.price_out),
        )

    def public(self) -> dict:
        """Cho giao diện: không trả bí mật, chỉ cho biết đã đặt chưa + 4 ký tự cuối."""
        d = asdict(self)
        for k in ("api_key", "omni_token", "asr_token"):
            v = d.pop(k)
            d[k + "_set"] = bool(v)
            d[k + "_hint"] = ("…" + v[-4:]) if len(v) >= 8 else ""
        d["data_dir"] = str(self.data_path)
        d["provider"] = self.provider or providers.detect(self.base_url)
        d["llm_ready"] = self.llm_ready
        return d

    def update(self, data: dict) -> None:
        names = {f.name: f.type for f in fields(self)}
        for k, v in data.items():
            if k not in names or v is None:
                continue
            if k in ("api_key", "omni_token", "asr_token") and v == "":  # để trống = giữ nguyên
                continue
            cur = getattr(self, k)
            if isinstance(cur, dict):
                if isinstance(v, dict):
                    setattr(self, k, v)
                continue
            try:
                if isinstance(cur, bool):
                    v = bool(v)
                elif isinstance(cur, int):
                    v = int(float(v))
                elif isinstance(cur, float):
                    v = float(v)
                else:
                    v = str(v).strip()
            except (TypeError, ValueError):
                raise ValueError(f"Giá trị không hợp lệ cho {k}: {v!r}") from None
            setattr(self, k, v)
        if data.get("clear_omni_token"):
            self.omni_token = ""
        if data.get("clear_asr_token"):
            self.asr_token = ""
        if self.tts not in ("edge", "omnivoice"):
            raise ValueError("Giọng đọc phải là edge hoặc omnivoice")
        if not 1024 <= self.port <= 65535:
            raise ValueError("Cổng phải trong khoảng 1024–65535")
        self.base_url = self.base_url.rstrip("/")
        if self.provider and self.provider not in providers.PROVIDERS:
            raise ValueError("Nhà cung cấp không hợp lệ")
        if not self.base_url.startswith(("http://", "https://")):
            raise ValueError("Base URL phải bắt đầu bằng http:// hoặc https://")
        self.omni_url = self.omni_url.rstrip("/")
        self.asr_url = self.asr_url.rstrip("/")


def _path() -> Path:
    return config_dir() / "config.json"


def from_env(env: dict) -> AppConfig:
    c = AppConfig()
    g = lambda k, d="": (env.get(k) or d).strip()  # noqa: E731
    c.api_key = g("LLM_API_KEY") or g("DASHSCOPE_API_KEY")
    c.base_url = g("LLM_BASE_URL", c.base_url)
    c.model = g("LLM_MODEL", c.model)
    extra = g("LLM_EXTRA_BODY", '{"enable_thinking": false}')
    try:
        c.thinking = bool(json.loads(extra).get("enable_thinking", True)) if extra else True
    except (json.JSONDecodeError, AttributeError):
        pass
    c.omni_url = g("OMNIVOICE_URL")
    c.omni_token = g("OMNIVOICE_TOKEN")
    c.tts = g("TTS_ENGINE") or ("omnivoice" if c.omni_url else "edge")
    for k, attr in (("LLM_CONCURRENCY", "concurrency"), ("LLM_PRICE_IN", "price_in"),
                    ("LLM_PRICE_OUT", "price_out"), ("USD_VND", "usd_vnd")):
        if g(k):
            try:
                setattr(c, attr, type(getattr(c, attr))(float(g(k))))
            except ValueError:
                pass
    return c


def load() -> tuple[AppConfig, bool]:
    """(cấu hình, lần_đầu). Lần đầu: nhập .env của thư mục hiện tại nếu có."""
    p = _path()
    if p.exists():
        try:
            raw = json.loads(p.read_text("utf-8"))
            c = AppConfig()
            for f in fields(c):
                if f.name in raw:
                    setattr(c, f.name, raw[f.name])
            return c, False
        except (json.JSONDecodeError, OSError):
            pass
    env_file = Path.cwd() / ".env"
    if env_file.exists():
        c = from_env({k: v or "" for k, v in dotenv_values(env_file).items()})
        c.data_dir = str(Path.cwd())  # repo cũ: giữ work/ + .cache/ đang có
    else:
        c = AppConfig()
    save(c)
    return c, True


def save(c: AppConfig) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(c), ensure_ascii=False, indent=2), "utf-8")
    if sys.platform != "win32":
        os.chmod(tmp, 0o600)  # có API key
    tmp.replace(p)
