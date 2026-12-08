"""Lấy phụ đề tiếng Anh của video YouTube (ưu tiên phụ đề người làm, sau đó phụ đề tự động) dạng json3.

json3 của phụ đề tự động có mốc thời gian tới từng từ (tOffsetMs) và không bị lặp chữ như vtt.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yt_dlp

from .models import Word

_TAG = re.compile(r"\[[^\]]*\]|♪+")


def extract_info(url: str, cookies_browser: str | None = None) -> dict:
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    if cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


def open_info(url: str, cookies_browser: str | None = None) -> tuple[dict, yt_dlp.YoutubeDL]:
    """Như extract_info nhưng giữ phiên yt-dlp (cookie TikTok / Douyin cấp lúc mở trang) để tải video sau bằng
    đúng phiên đó — mở trang lần hai hay bị TikTok chặn 403. Người gọi tự đóng (ydl.close()).
    cookies_browser: "chrome" / "edge" / "firefox"… → yt-dlp đọc cookie của trình duyệt đó (Douyin bắt buộc)."""
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True}
    if cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    ydl = yt_dlp.YoutubeDL(opts)
    try:
        return ydl.extract_info(url, download=False, process=False), ydl
    except BaseException:
        ydl.close()
        raise


def _json3_url(formats: list[dict]) -> str | None:
    for f in formats:
        if f.get("ext") == "json3":
            return f["url"]
    return None


def pick_track(info: dict, lang: str = "en") -> tuple[str, str, str]:
    """Trả (url json3, 'manual' | 'auto', mã ngôn ngữ)."""
    manual = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}
    for key in [k for k in manual if k == lang] + sorted(k for k in manual if k.startswith(lang + "-")):
        url = _json3_url(manual[key])
        if url:
            return url, "manual", key
    for key in (f"{lang}-orig", lang):
        if key in auto:
            url = _json3_url(auto[key])
            if url:
                return url, "auto", key
    raise RuntimeError("Video không có phụ đề tiếng Anh (cả thủ công lẫn tự động).")


def download_json3(url: str) -> dict:
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
        return json.loads(ydl.urlopen(url).read().decode("utf-8"))


def parse_json3(data: dict) -> list[Word]:
    """json3 → danh sách từ có mốc bắt đầu. Bỏ [Music], [Applause], ♪…

    Phụ đề thủ công không có mốc từng từ: chia đều thời gian của event cho các từ.
    """
    words: list[Word] = []
    events = [ev for ev in data.get("events", []) if ev.get("segs")]
    for k, ev in enumerate(events):
        segs = ev["segs"]
        t0 = ev.get("tStartMs", 0) / 1000
        t_end = t0 + ev.get("dDurationMs", 0) / 1000
        if k + 1 < len(events):
            # phụ đề dạng dòng cuộn (2 dòng chồng thời gian lên nhau, không có mốc từng từ): chia đều tới hết
            # dDuration làm chữ của dòng sau xen vào giữa dòng trước khi sắp theo thời gian → cắt ở event kế
            nxt = events[k + 1].get("tStartMs", 0) / 1000
            if nxt > t0:
                t_end = min(t_end, nxt)
        pieces = [(t0 + s.get("tOffsetMs", 0) / 1000, s.get("utf8", "")) for s in segs]
        for i, (t, txt) in enumerate(pieces):
            toks = _TAG.sub(" ", txt).split()
            if not toks:
                continue
            nxt = pieces[i + 1][0] if i + 1 < len(pieces) else t_end
            span = max(nxt - t, 0.05 * len(toks))
            for j, tok in enumerate(toks):
                words.append(Word(t + span * j / len(toks), tok))
    words.sort(key=lambda w: w.start)
    return words


def download_video(url: str, workdir: Path, max_height: int, ffmpeg: str, progress=None, name: str = "video",
                   session: tuple[dict, yt_dlp.YoutubeDL] | None = None, cookies_browser: str | None = None) -> Path:
    """Tải video ≤ max_height vào workdir/<name>.mp4 (đã có thì yt-dlp bỏ qua). progress(phần 0..1) nếu có."""
    h = max_height
    hooks = []
    if progress:
        def hook(d: dict) -> None:
            if d.get("status") == "downloading":
                tot = d.get("total_bytes") or d.get("total_bytes_estimate")
                if tot:
                    progress(min(1.0, d.get("downloaded_bytes", 0) / tot))
        hooks.append(hook)
    opts = {
        # ưu tiên H.264 (avc1): AV1 / VP9 nhiều máy / trình phát cũ không mở được
        "format": (
            f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={h}][ext=mp4]+ba[ext=m4a]"
            f"/b[height<={h}][ext=mp4]/bv*[height<={h}]+ba/b"
        ),
        "merge_output_format": "mp4",
        "outtmpl": str(workdir / f"{name}.%(ext)s"),
        "progress_hooks": hooks,
        "retries": 10,
        "fragment_retries": 10,
        "ffmpeg_location": ffmpeg,
        "quiet": True,
        "noprogress": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    if cookies_browser and session is None:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    if session is not None:  # dùng lại phiên lúc Kiểm tra link (cookie TikTok) → không mở trang lần hai
        raw, ydl = session
        ydl.params.update({**opts, "outtmpl": {"default": opts["outtmpl"]}})  # YoutubeDL đã khởi tạo: outtmpl dạng dict
        for hk in hooks:
            ydl.add_progress_hook(hk)
        try:
            ydl.process_ie_result(dict(raw), download=True)
        finally:
            for hk in hooks:
                if hk in ydl._progress_hooks:
                    ydl._progress_hooks.remove(hk)
    else:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
    for p in sorted(workdir.glob(f"{name}.*")):
        if p.suffix not in (".part", ".ytdl") and ".f" not in p.stem:
            return p
    raise RuntimeError("Tải video thất bại.")
