"""Cổng API tương thích OpenAI đứng trước Ollama, cho dubAvid gọi LLM chạy trên Colab / máy riêng qua Cloudflare Tunnel.

    python llm_proxy.py --token BI_MAT --model qwen3.5:9b --port 8040     # Ollama ở 127.0.0.1:11434

Vì sao không mở thẳng Ollama ra Internet:
- Ollama không có token → ai biết URL cũng dùng được GPU của bạn. Cổng này bắt `Authorization: Bearer <token>`.
- Model mới (Qwen 3.5, Gemma 4) là model suy nghĩ: cổng /v1 của Ollama không tắt được suy nghĩ → chậm gấp nhiều lần.
  Ở đây gọi API gốc /api/chat với think=false, format=json, num_ctx đủ lớn cho lô 30 câu.
- Cloudflare cắt request không có phản hồi sau 100 s (lỗi 524). Dịch lô dài trên T4 có thể lâu hơn → sau 80 s chưa
  xong thì gửi trước mã 200 rồi gửi dấu cách giữ kết nối tới khi có kết quả (JSON có khoảng trắng đầu vẫn hợp lệ).

API: GET /health · GET /v1/models · POST /v1/chat/completions (không stream).
Chỉ dùng thư viện chuẩn + aiohttp (Colab có sẵn).
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import time
import uuid

import aiohttp
from aiohttp import web

ARGS: argparse.Namespace
SESSION = web.AppKey("session", aiohttp.ClientSession)
EARLY_HEADERS_S = 80  # chưa xong sau bấy nhiêu giây → gửi header + giữ kết nối (Cloudflare cắt ở 100 s)


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


@web.middleware
async def auth(request: web.Request, handler):
    if ARGS.token and not hmac.compare_digest(request.headers.get("Authorization", ""), f"Bearer {ARGS.token}"):
        await request.read()  # đọc hết thân trước khi trả lỗi (Cloudflare báo 502 nếu đóng giữa chừng)
        return web.json_response({"error": {"message": "Sai token", "type": "invalid_request_error"}}, status=401)
    return await handler(request)


async def health(request: web.Request) -> web.Response:
    s: aiohttp.ClientSession = request.app[SESSION]
    async with s.get(f"{ARGS.ollama}/api/version") as r:
        ver = (await r.json()).get("version")
    return web.json_response({"ok": True, "model": ARGS.model, "ollama": ver, "num_ctx": ARGS.num_ctx})


async def models(request: web.Request) -> web.Response:
    s: aiohttp.ClientSession = request.app[SESSION]
    async with s.get(f"{ARGS.ollama}/api/tags") as r:
        tags = (await r.json()).get("models") or []
    return web.json_response({"object": "list", "data": [
        {"id": m["name"], "object": "model", "created": 0, "owned_by": "ollama"} for m in tags]})


def to_native(body: dict) -> dict:
    opts = {"num_ctx": ARGS.num_ctx}
    if body.get("temperature") is not None:
        opts["temperature"] = body["temperature"]
    if body.get("max_tokens") or body.get("max_completion_tokens"):
        opts["num_predict"] = body.get("max_tokens") or body.get("max_completion_tokens")
    req = {"model": body.get("model") or ARGS.model, "messages": body.get("messages") or [], "stream": False,
           "options": opts, "keep_alive": -1}
    if ARGS.think != "auto":
        req["think"] = ARGS.think == "on"
    if (body.get("response_format") or {}).get("type") in ("json_object", "json_schema"):
        req["format"] = "json"
    return req


def to_openai(model: str, res: dict) -> dict:
    return {
        "id": "chatcmpl-" + uuid.uuid4().hex[:24], "object": "chat.completion", "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "finish_reason": "length" if res.get("done_reason") == "length" else "stop",
                     "message": {"role": "assistant", "content": (res.get("message") or {}).get("content", "")}}],
        "usage": {"prompt_tokens": res.get("prompt_eval_count", 0), "completion_tokens": res.get("eval_count", 0),
                  "total_tokens": res.get("prompt_eval_count", 0) + res.get("eval_count", 0)},
    }


async def call_ollama(s: aiohttp.ClientSession, req: dict) -> tuple[int, dict]:
    async with s.post(f"{ARGS.ollama}/api/chat", json=req) as r:
        data = await r.json(content_type=None)
        if r.status == 400 and "think" in req and "think" in str(data.get("error", "")).lower():
            req = {k: v for k, v in req.items() if k != "think"}  # model không hỗ trợ suy nghĩ → bỏ tham số
            return await call_ollama(s, req)
        return r.status, data


async def chat(request: web.Request) -> web.StreamResponse:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": {"message": "JSON hỏng"}}, status=400)
    if body.get("stream"):
        return web.json_response({"error": {"message": "stream chưa hỗ trợ"}}, status=400)
    req = to_native(body)
    t0 = time.time()
    task = asyncio.ensure_future(call_ollama(request.app[SESSION], req))
    done, _ = await asyncio.wait({task}, timeout=EARLY_HEADERS_S)
    if done:
        status, data = task.result()
        log(f"{req['model']} · {time.time() - t0:.1f}s · {data.get('eval_count', 0)} token ra · HTTP {status}")
        if status != 200:
            return web.json_response({"error": {"message": str(data.get("error") or data)[:500]}}, status=status)
        return web.json_response(to_openai(req["model"], data))
    # lâu quá → gửi header ngay, giữ kết nối bằng dấu cách, cuối cùng gửi JSON (lỗi cũng trả trong thân 200)
    resp = web.StreamResponse(status=200, headers={"Content-Type": "application/json"})
    await resp.prepare(request)
    while not task.done():
        await resp.write(b" ")
        await asyncio.wait({task}, timeout=15)
    status, data = task.result()
    log(f"{req['model']} · {time.time() - t0:.1f}s (giữ kết nối) · {data.get('eval_count', 0)} token ra · HTTP {status}")
    out = to_openai(req["model"], data) if status == 200 else {"error": {"message": str(data.get("error"))[:500]}}
    await resp.write(json.dumps(out, ensure_ascii=False).encode())
    await resp.write_eof()
    return resp


async def on_start(app: web.Application) -> None:
    app[SESSION] = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1800))


async def on_stop(app: web.Application) -> None:
    await app[SESSION].close()


def main() -> None:
    global ARGS
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8040)
    p.add_argument("--ollama", default="http://127.0.0.1:11434")
    p.add_argument("--model", required=True, help="model mặc định khi request không ghi model")
    p.add_argument("--token", default="")
    p.add_argument("--num-ctx", type=int, default=16384, help="cửa sổ ngữ cảnh (lô 30 câu cần ~6–8 nghìn token)")
    p.add_argument("--think", choices=["off", "on", "auto"], default="off", help="chế độ suy nghĩ của model")
    p.add_argument("--early-headers", type=float, default=80, help=argparse.SUPPRESS)  # để test
    args = p.parse_args()
    app = build_app(args)
    log(f"dubAvid LLM proxy · http://{args.host}:{args.port}/v1 → Ollama {args.ollama} · model {args.model}")
    web.run_app(app, host=args.host, port=args.port, print=None)


def build_app(args: argparse.Namespace) -> web.Application:
    """App aiohttp của cổng (chạy riêng, hoặc gắn vào server ứng dụng desktop bằng add_subapp)."""
    global ARGS, EARLY_HEADERS_S
    ARGS = args
    EARLY_HEADERS_S = getattr(args, "early_headers", 80)
    app = web.Application(middlewares=[auth], client_max_size=32 * 1024**2)
    app.on_startup.append(on_start)
    app.on_cleanup.append(on_stop)
    app.router.add_get("/health", health)
    app.router.add_get("/v1/models", models)
    app.router.add_post("/v1/chat/completions", chat)
    return app


def embedded(model: str = "qwen3.5:9b", ollama: str = "http://127.0.0.1:11434") -> web.Application:
    """Cổng chạy trong ứng dụng desktop, không token (chỉ nghe 127.0.0.1). Đổi model: set_model()."""
    return build_app(argparse.Namespace(host="127.0.0.1", port=0, ollama=ollama, model=model, token="",
                                        num_ctx=16384, think="off", early_headers=600))


def set_model(model: str) -> None:
    ARGS.model = model


if __name__ == "__main__":
    main()
