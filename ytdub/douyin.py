"""Douyin không qua yt-dlp: extractor Douyin của yt-dlp gọi API web cần chữ ký a_bogus → luôn bị 403 ("Fresh cookies
are needed"). Trang chia sẻ cho điện thoại (iesdouyin.com/share/video/<id>) lại nhúng sẵn thông tin video trong
window._ROUTER_DATA nếu gửi kèm cookie douyin.com của trình duyệt → lấy tiêu đề, ảnh bìa, link phát (bỏ logo: /playwm/
→ /play/) rồi tải thẳng file mp4.

Trả về dict cùng dạng info của yt-dlp (id, title, duration, thumbnail, uploader, extractor_key, webpage_url) để phần còn
lại của ứng dụng dùng chung.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
      "Version/17.0 Mobile/15E148 Safari/604.1")
ID_RE = re.compile(r"douyin\.com/(?:video|note|share/video)/(\d{8,})|[?&](?:modal_id|vid)=(\d{8,})")


class DouyinError(RuntimeError):
    pass


def is_douyin(url: str) -> bool:
    return "douyin.com" in url


def load_cookies(browser: str) -> dict[str, str]:
    """Cookie douyin.com của trình duyệt (yt-dlp đọc + giải mã như --cookies-from-browser). Chỉ lấy cookie Douyin."""
    import yt_dlp

    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "cookiesfrombrowser": (browser,)}) as y:
        return {c.name: c.value for c in y.cookiejar if "douyin.com" in (c.domain or "") and c.name}


def _session():
    from curl_cffi import requests

    return requests.Session(impersonate="safari_ios", headers={"User-Agent": UA}, timeout=30)


def video_id(url: str, cookies: dict[str, str]) -> str:
    m = ID_RE.search(url)
    if m:
        return m.group(1) or m.group(2)
    if "v.douyin.com" in url or "iesdouyin.com" in url:  # link rút gọn trong nút Chia sẻ → theo chuyển hướng
        with _session() as s:
            r = s.get(url, cookies=cookies, allow_redirects=True)
            m = ID_RE.search(str(r.url))
            if m:
                return m.group(1) or m.group(2)
    raise DouyinError("Không thấy mã video trong link Douyin")


def fetch_info(url: str, cookies: dict[str, str]) -> dict:
    if not cookies:
        raise DouyinError("cookie")
    vid = video_id(url, cookies)
    with _session() as s:
        r = s.get(f"https://www.iesdouyin.com/share/video/{vid}/", cookies=cookies)
    h = r.text
    k = h.find("_ROUTER_DATA")
    if r.status_code != 200 or k < 0:
        raise DouyinError(f"Douyin trả trang lạ (HTTP {r.status_code})")
    data, _ = json.JSONDecoder().raw_decode(h[h.index("=", k) + 1:].lstrip())
    page = next((v for k_, v in (data.get("loaderData") or {}).items() if k_.startswith("video") and v), {}) or {}
    items = ((page.get("videoInfoRes") or {}).get("item_list")) or []
    if not items:
        raise DouyinError("cookie")  # không có cookie hợp lệ thì trang không kèm thông tin video
    it = items[0]
    v = it.get("video") or {}
    play = [u for u in (v.get("play_addr") or {}).get("url_list") or [] if u]
    if not play:
        raise DouyinError("Video này không có luồng phát (có thể là bài ảnh)")
    cover = ((v.get("cover") or {}).get("url_list") or [""])[0]
    desc = (it.get("desc") or "").strip()
    title = re.sub(r"\s*#\S+", "", desc).strip() or desc or f"Douyin {vid}"
    return {
        "id": vid,
        "title": title,
        "description": desc,
        "duration": round((v.get("duration") or 0) / 1000, 1) or None,
        "thumbnail": cover,
        "uploader": (it.get("author") or {}).get("nickname") or "",
        "extractor_key": "Douyin",
        "webpage_url": f"https://www.douyin.com/video/{vid}",
        "width": v.get("width"),
        "height": v.get("height"),
        "_play_url": play[0].replace("/playwm/", "/play/"),  # bỏ logo Douyin
    }


def download(info: dict, out: Path, cookies: dict[str, str], progress=None, max_height: int = 1080) -> Path:
    url = info["_play_url"]
    ratio = "1080p" if max_height >= 1080 else "720p" if max_height >= 720 else "540p"
    url = re.sub(r"ratio=\d+p", f"ratio={ratio}", url)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part")
    with _session() as s:
        r = s.get(url, cookies=cookies, headers={"Referer": "https://www.douyin.com/"}, stream=True,
                  allow_redirects=True, timeout=600)
        if r.status_code != 200 or "video" not in (r.headers.get("content-type") or ""):
            raise DouyinError(f"Tải video Douyin lỗi (HTTP {r.status_code})")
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
        raise DouyinError("File tải về rỗng")
    tmp.replace(out)
    return out
