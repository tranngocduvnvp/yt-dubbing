"""TikTok không qua yt-dlp: trang web bản máy tính của TikTok hay trả 403 cho yt-dlp (kể cả có cookie). Bản trang cho
iPhone (curl_cffi giả Safari iOS) lại nhúng sẵn thông tin video trong <script id="api-data"> — kèm link phát mp4.
Link phát chỉ dùng được với cookie của chính phiên vừa mở trang (tt_chain_token) → tải ngay trong cùng phiên.

Trả dict cùng dạng info của yt-dlp như ytdub.douyin.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ID_RE = re.compile(r"tiktok\.com/(?:@[^/]+/video|v|embed(?:/v2)?|player/v1)/(\d{8,})")


class TikTokError(RuntimeError):
    pass


def is_tiktok(url: str) -> bool:
    return "tiktok.com" in url


def _session():
    from curl_cffi import requests

    return requests.Session(impersonate="safari_ios", timeout=30)


def _page(s, url: str) -> tuple[dict, str]:
    """(itemStruct, link trang chuẩn). Link rút gọn (vm.tiktok.com / vt.tiktok.com) tự theo chuyển hướng."""
    m = ID_RE.search(url)
    if not m:
        r = s.get(url, allow_redirects=True)
        m = ID_RE.search(str(r.url))
        if not m:
            raise TikTokError("Không thấy mã video trong link TikTok")
    vid = m.group(1)
    page = url if "/video/" in url else f"https://www.tiktok.com/@_/video/{vid}"
    r = s.get(page, allow_redirects=True)
    blob = re.search(r'<script id="api-data"[^>]*>(.+?)</script>', r.text, re.S)
    if r.status_code != 200 or not blob:
        raise TikTokError(f"TikTok trả trang lạ (HTTP {r.status_code})")
    det = json.loads(blob.group(1)).get("videoDetail") or {}
    it = (det.get("itemInfo") or {}).get("itemStruct") or {}
    if not it.get("video"):
        raise TikTokError(f"TikTok không trả video ({det.get('statusMessage') or det.get('statusCode') or 'trống'})"
                          " — video riêng tư, đã xoá hoặc bị chặn theo vùng")
    return it, page


def fetch_info(url: str) -> dict:
    with _session() as s:
        it, page = _page(s, url)
    v = it["video"]
    desc = (it.get("desc") or "").strip()
    author = it.get("author") or {}
    return {
        "id": str(it.get("id")),
        "title": re.sub(r"\s*#\S+", "", desc).strip() or desc or f"TikTok {it.get('id')}",
        "description": desc,
        "duration": v.get("duration") or None,
        "thumbnail": v.get("cover") or v.get("originCover") or "",
        "uploader": author.get("nickname") or author.get("uniqueId") or "",
        "extractor_key": "TikTok",
        "webpage_url": f"https://www.tiktok.com/@{author.get('uniqueId') or '_'}/video/{it.get('id')}",
        "width": v.get("width"),
        "height": v.get("height"),
    }


def download(url: str, out: Path, progress=None) -> Path:
    """Mở lại trang (lấy link phát + cookie mới) rồi tải ngay trong cùng phiên."""
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part")
    with _session() as s:
        it, _ = _page(s, url)
        v = it["video"]
        src = v.get("playAddr") or v.get("downloadAddr")
        if not src:
            raise TikTokError("Video này không có luồng phát (có thể là bài ảnh)")
        r = s.get(src, headers={"Referer": "https://www.tiktok.com/"}, stream=True, timeout=600)
        if r.status_code != 200 or "video" not in (r.headers.get("content-type") or ""):
            raise TikTokError(f"Tải video TikTok lỗi (HTTP {r.status_code})")
        total = int(r.headers.get("content-length") or 0)
        got = 0
        with tmp.open("wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                f.write(chunk)
                got += len(chunk)
                if progress and total:
                    progress(min(1.0, got / total))
    if got < 10_000:
        tmp.unlink(missing_ok=True)
        raise TikTokError("File tải về rỗng")
    tmp.replace(out)
    return out
