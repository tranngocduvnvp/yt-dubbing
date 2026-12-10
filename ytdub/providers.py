"""Nhà cung cấp LLM có API tương thích OpenAI (chat/completions). Ứng dụng chọn một mục ở đây → điền sẵn base URL;
danh sách model lấy trực tiếp từ GET <base_url>/models của nhà cung cấp (không ghi cứng tên model hay giá — đổi liên
tục). `model` ở đây chỉ là gợi ý ban đầu, người dùng sửa được.

Tham số riêng: chỉ DashScope (Qwen) nhận {"enable_thinking": false}. Nhà cung cấp khác không gửi — Translator còn tự bỏ
response_format / temperature / extra_body nếu nhà cung cấp báo 400 vì tham số đó.
"""

from __future__ import annotations

PROVIDERS: dict[str, dict] = {
    "qwen_intl": {"name": "Qwen · Alibaba (quốc tế)", "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
                  "model": "qwen3.8-flash", "key_url": "https://modelstudio.console.alibabacloud.com/?tab=apikey"},
    "qwen_cn": {"name": "Qwen · Alibaba (Trung Quốc)", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "model": "qwen3.8-flash", "key_url": "https://bailian.console.aliyun.com/?tab=apikey"},
    "openai": {"name": "OpenAI (GPT)", "base_url": "https://api.openai.com/v1", "model": "",
               "key_url": "https://platform.openai.com/api-keys"},
    "gemini": {"name": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "model": "", "key_url": "https://aistudio.google.com/apikey"},
    "groq": {"name": "Groq", "base_url": "https://api.groq.com/openai/v1", "model": "",
             "key_url": "https://console.groq.com/keys"},
    "deepseek": {"name": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "model": "",
                 "key_url": "https://platform.deepseek.com/api_keys"},
    "openrouter": {"name": "OpenRouter (nhiều model)", "base_url": "https://openrouter.ai/api/v1", "model": "",
                   "key_url": "https://openrouter.ai/keys"},
    "ollama": {"name": "Ollama (chạy trên máy)", "base_url": "http://127.0.0.1:11434/v1", "model": "",
               "key_url": "", "no_key": True},
    # tab Máy chủ → LLM → Máy này: Ollama do ứng dụng tự chạy, gọi qua cổng /llm/v1 của chính server app
    "local": {"name": "Máy này (dubAvid tự chạy Ollama)", "base_url": "", "model": "qwen3.5:9b", "key_url": "",
              "no_key": True, "hint": "Cài + chạy ở tab Máy chủ → LLM → Chạy trên máy này"},
    # colab/llm_colab.ipynb: Ollama trên GPU Colab + cổng API có token (colab/llm_proxy.py) qua Cloudflare Tunnel
    "colab": {"name": "Colab / máy riêng (notebook llm_colab)", "base_url": "", "model": "qwen3.5:9b", "key_url": "",
              "hint": "Base URL + token + model do ô cuối notebook colab/llm_colab.ipynb in ra"},
    "custom": {"name": "Tuỳ chỉnh (tương thích OpenAI)", "base_url": "", "model": "", "key_url": ""},
}


def detect(base_url: str) -> str:
    """Đoán nhà cung cấp từ base URL (cấu hình cũ chưa có trường provider)."""
    u = (base_url or "").rstrip("/")
    for pid, p in PROVIDERS.items():
        if p["base_url"] and u == p["base_url"]:
            return pid
    for pid, host in (("qwen_intl", "dashscope-intl"), ("qwen_cn", "dashscope.aliyuncs"), ("openai", "api.openai.com"),
                      ("gemini", "generativelanguage"), ("groq", "groq.com"), ("deepseek", "deepseek.com"),
                      ("openrouter", "openrouter.ai"), ("ollama", ":11434"), ("colab", "trycloudflare.com"), ("local", "/llm/v1")):
        if host in u:
            return pid
    return "custom"


def extra_body(base_url: str, thinking: bool) -> dict | None:
    """Tham số riêng của nhà cung cấp. DashScope: tắt chế độ suy nghĩ cho nhanh + rẻ."""
    if "dashscope" in (base_url or ""):
        return None if thinking else {"enable_thinking": False}
    return None


def public() -> list[dict]:
    return [{"id": k, **v} for k, v in PROVIDERS.items()]
