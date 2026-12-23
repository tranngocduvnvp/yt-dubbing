"""Việc nền của ứng dụng desktop: tạo video đã thuyết minh.

- offline: dán link YouTube → lấy phụ đề → dịch → sinh giọng → tải video → ghép giọng + đốt phụ đề → out/<id>.<kiểu>.mp4
- export: dùng lại bản dịch + giọng đã có từ lúc xem trực tiếp (work/<id>/live/) → chỉ tải video + ghép, không tốn
  LLM / GPU. Phần video chưa xem có thuyết minh thì giữ tiếng gốc (hoặc chỉ xuất tới chỗ đã dịch).

Mỗi lần chỉ chạy một việc (ffmpeg mã hoá hình + GPU sinh giọng đều nặng); việc sau xếp hàng. Lịch sử lưu ở
.cache/jobs.json. Kèm ảnh xem trước kiểu phụ đề: đốt ASS lên ảnh bìa video bằng chính ffmpeg/libass như lúc xuất →
xem trước giống hệt video ra.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import json
import re
import shutil
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import aiohttp
import numpy as np

from .. import asr, audio, bilingual, douyin, subs, tiktok
from ..bilingual import SubStyle
from ..models import Segment
from ..omnivoice import OmniVoiceError, _wav_to_float
from ..pipeline import Options, compute_slots, fit_segments, fit_segments_omni, place, write_srt
from ..segment import chunk_words, compute_chunk_slots
from . import library, localvid

VID_IN_URL = re.compile(r"(?:v=|/shorts/|youtu\.be/|/embed/|/live/)([A-Za-z0-9_-]{11})")
SAMPLE = ("Hôm nay chúng ta sẽ tìm hiểu cách mô hình này hoạt động từ bên trong.",
          "Today we're going to look at how this model actually works under the hood.")


def video_id(url: str) -> str | None:
    url = url.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url):
        return url
    m = VID_IN_URL.search(url)
    return m.group(1) if m else None


def thumb_of(info: dict) -> str:
    """Ảnh bìa từ info yt-dlp (info thô chưa xử lý chỉ có danh sách thumbnails)."""
    if info.get("thumbnail"):
        return info["thumbnail"]
    ts = [t for t in info.get("thumbnails") or [] if t.get("url")]
    return max(ts, key=lambda t: (t.get("preference") or 0, t.get("width") or 0))["url"] if ts else ""


def source_id(info: dict) -> str:
    """Tên thư mục cho video: YouTube giữ id 11 ký tự (khớp dữ liệu xem trực tiếp); nguồn khác "<nền tảng>-<id>"."""
    vid = str(info.get("id") or "")
    key = (info.get("extractor_key") or info.get("extractor") or "web").lower()
    if key.startswith("youtube") and re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        return vid
    tag = {"tiktok": "tt", "douyin": "dy", "bilibili": "bili", "kuaishou": "ks", "xiaohongshu": "xhs"}.get(key, key[:8])
    clean = re.sub(r"[^A-Za-z0-9_-]", "", f"{tag}-{vid}")[:48]
    return clean if len(clean) >= 6 else clean.ljust(6, "0")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


@functools.lru_cache(maxsize=1)
def _ffmpeg_ass() -> str:
    return audio.ffmpeg_with_libass()


# ---------------------------------------------------------------- xem trước
def render_preview(work_tmp: Path, bg: Path | None, vi: str, en: str, style: SubStyle, w: int = 1280,
                   h: int = 720) -> bytes:
    """Một khung hình 16:9: ảnh bìa video + phụ đề theo `style`, vẽ bằng ffmpeg/libass (giống video xuất ra)."""
    import subprocess

    work_tmp.mkdir(parents=True, exist_ok=True)
    shutil.copytree(bilingual.FONTS_DIR, work_tmp / "fonts", dirs_exist_ok=True)
    key = uuid.uuid4().hex[:10]
    ass, out = work_tmp / f"p_{key}.ass", work_tmp / f"p_{key}.jpg"
    seg = Segment(id=0, start=0.0, end=10.0, en=en, vi=vi, dur=0.0)
    bilingual.write_ass([seg], ass, w, h, None, style)
    src = ["-i", str(bg)] if bg and bg.exists() else ["-f", "lavfi", "-i", f"color=c=0x1b2230:s={w}x{h}"]
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    if style.mode != "none":
        vf += f",ass=filename={ass.name}:fontsdir=fonts"
    try:
        subprocess.run([_ffmpeg_ass(), "-y", "-v", "error", *src, "-vf", vf, "-frames:v", "1", "-q:v", "3", out.name],
                       check=True, cwd=work_tmp, capture_output=True, timeout=20)
        return out.read_bytes()
    finally:
        ass.unlink(missing_ok=True)
        out.unlink(missing_ok=True)


async def thumbnail(cache: Path, vid: str, url: str | None = None) -> Path | None:
    """Ảnh bìa (YouTube: maxres → hq; nguồn khác: `url` yt-dlp trả), cache ở .cache/thumbs/<id>.jpg."""
    p = cache / f"{vid}.jpg"
    if p.exists() and p.stat().st_size > 2000:
        return p
    cache.mkdir(parents=True, exist_ok=True)
    if url and url.startswith("data:image/"):  # video trên máy: ảnh bìa ffmpeg cắt sẵn
        try:
            p.write_bytes(base64.b64decode(url.split(",", 1)[1]))
            return p
        except (ValueError, IndexError, OSError):
            return None
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
            urls = [f"https://i.ytimg.com/vi/{vid}/{n}.jpg" for n in ("maxresdefault", "sddefault", "hqdefault")]
            for u in ([url] if url and len(vid) != 11 else urls):
                async with s.get(u) as r:
                    if r.status == 200:
                        data = await r.read()
                        if len(data) > 2000:  # ảnh "không có" của YouTube ~1 KB
                            p.write_bytes(data)
                            return p
    except Exception:
        pass
    return None


SAMPLE_ZH = ("Hôm nay chúng ta sẽ tìm hiểu cách xây một ngôi nhà từ móng đến mái.", "今天我们来看看一座房子是怎样从地基一直建到屋顶的。")


def sample_lines(work: Path, vid: str | None, lang: str = "en") -> tuple[str, str]:
    """Câu mẫu cho xem trước: một câu thật của video (dài vừa, để thấy cả lúc xuống dòng), không có thì câu mẫu."""
    if vid and library.VID_RE.match(vid):
        segs, _ = library.load_segments(work, vid)
        segs = [s for s in segs if s.get("vi", "").strip() and s.get("en", "").strip()]
        if segs:
            s = min(segs, key=lambda s: abs(len(s["vi"]) - 95))
            return s["vi"], s["en"]
    return SAMPLE_ZH if lang in ("zh", "ja", "yue") else SAMPLE


# ---------------------------------------------------------------- việc
class NoSpeech(Exception):
    """Video không có lời nói (chỉ nhạc / tiếng động) — báo cho người dùng, không tính là lỗi."""


@dataclass
class Job:
    id: str
    kind: str  # offline | export
    vid: str
    url: str
    title: str = ""
    opts: dict = field(default_factory=dict)
    thumb: str = ""  # ảnh bìa (nguồn không phải YouTube)
    state: str = "queued"  # queued | running | done | error | cancelled
    stage: str = "Đang chờ"
    progress: float = 0.0
    busy: bool = False  # đang ở bước không đo được tiến độ (dịch, sinh giọng) → thanh chạy vô định
    error: str = ""
    output: str = ""
    note: str = ""
    created: float = field(default_factory=time.time)
    started: float = 0.0
    finished: float = 0.0

    def public(self) -> dict:
        return asdict(self)


class JobManager:
    def __init__(self, desk) -> None:
        self.desk = desk
        self.jobs: dict[str, Job] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.lock = asyncio.Lock()
        self.file = desk.data / ".cache/jobs.json"
        self._load()

    # --- lưu / nạp lịch sử
    def _load(self) -> None:
        try:
            rows = json.loads(self.file.read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        for r in rows[-60:]:
            try:
                j = Job(**{k: v for k, v in r.items() if k in Job.__dataclass_fields__})
            except TypeError:
                continue
            if j.state in ("queued", "running"):
                j.state, j.error, j.busy = "error", "Ứng dụng đã tắt giữa chừng — bấm Làm lại", False
            self.jobs[j.id] = j

    def _save(self) -> None:
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            rows = sorted((j.public() for j in self.jobs.values()), key=lambda r: r["created"])[-60:]
            self.file.write_text(json.dumps(rows, ensure_ascii=False), "utf-8")
        except OSError:
            pass

    def list(self) -> list[dict]:
        return [j.public() for j in sorted(self.jobs.values(), key=lambda j: -j.created)]

    # --- điều khiển
    def submit(self, kind: str, vid: str, url: str, opts: dict, title: str = "") -> Job:
        thumb = thumb_of(self.desk.probe_cache.get(vid) or {})
        j = Job(id=uuid.uuid4().hex[:10], kind=kind, vid=vid, url=url, title=title, opts=opts,
                thumb=thumb if len(vid) != 11 else "")
        self.jobs[j.id] = j
        self.tasks[j.id] = asyncio.ensure_future(self._run(j))
        self._save()
        return j

    def retry(self, jid: str) -> Job:
        old = self.jobs[jid]
        if old.vid not in self.desk.probe_cache and old.thumb:
            self.desk.probe_cache[old.vid] = {"thumbnail": old.thumb, "_url": old.url}
        return self.submit(old.kind, old.vid, old.url, old.opts, old.title)

    def cancel(self, jid: str) -> None:
        t = self.tasks.get(jid)
        if t and not t.done():
            t.cancel()

    def remove(self, jid: str) -> None:
        self.cancel(jid)
        self.jobs.pop(jid, None)
        self._save()

    def _set(self, j: Job, stage: str | None = None, progress: float | None = None, busy: bool | None = None) -> None:
        if stage is not None:
            j.stage = stage
        if progress is not None:
            j.progress = max(j.progress, min(1.0, progress))
        if busy is not None:
            j.busy = busy

    async def _run(self, j: Job) -> None:
        try:
            async with self.lock:  # một việc một lúc
                j.state, j.started = "running", time.time()
                self._save()
                if j.kind == "offline":
                    await self._offline(j)
                else:
                    await self._export(j)
            j.state, j.stage, j.progress, j.busy = "done", "Xong", 1.0, False
            log(f"[xuất] xong {j.vid} → {j.output}")
        except asyncio.CancelledError:
            j.state, j.stage, j.busy = "cancelled", "Đã huỷ", False
        except NoSpeech as e:  # không phải lỗi: video không có gì để thuyết minh
            j.state, j.stage, j.busy, j.note = "nospeech", "Không có lời nói", False, str(e)
            log(f"[xuất] {j.vid}: {e}")
        except Exception as e:  # noqa: BLE001
            j.state, j.busy = "error", False
            j.error = f"{e}"[:400] or type(e).__name__
            log(f"[xuất] lỗi {j.vid}: {j.error}")
        finally:
            j.finished = time.time()
            self.tasks.pop(j.id, None)
            self._save()

    # --- các bước chung
    def _out_path(self, j: Job, style: SubStyle, until: float | None) -> Path:
        tag = ("live." if j.kind == "export" else "") + (style.mode if style.mode != "none" else "nosub")
        if until:
            tag += f".{int(until)}s"
        out = self.desk.out / f"{j.vid}.{tag}.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        return out

    async def _download(self, j: Job, workdir: Path, height: int, lo: float, hi: float) -> Path:
        self._set(j, f"Tải video ({height}p)", lo, False)
        loop = asyncio.get_running_loop()

        def prog(x: float) -> None:
            loop.call_soon_threadsafe(self._set, j, None, lo + (hi - lo) * x)

        if localvid.is_local(j.url):  # video trên máy: dùng thẳng file gốc
            p = Path(j.url)
            if not p.is_file():
                raise RuntimeError(f"Không thấy file video: {p} (đã bị xoá hoặc chuyển chỗ?)")
            return p
        # lần đầu dùng phiên lúc Kiểm tra link (TikTok / Douyin chặn mở trang lần hai); sau đó mở phiên mới
        if douyin.is_douyin(j.url):  # Douyin: tải thẳng mp4 từ link phát lấy lúc Kiểm tra
            out = workdir / f"video_{height}p.mp4"
            if out.exists() and out.stat().st_size > 10_000:
                return out
            for attempt in range(2):
                info = self.desk.probe_cache.get(j.vid) or {}
                try:
                    if "_play_url" not in info or attempt:  # link phát hết hạn → đọc lại trang
                        info = await asyncio.to_thread(self.desk.douyin_info, j.url)
                        self.desk.probe_cache[j.vid] = {**info, "_url": j.url}
                    cookies = await asyncio.to_thread(self.desk.douyin_cookies)
                    return await asyncio.to_thread(douyin.download, info, out, cookies, prog, height)
                except Exception as e:  # noqa: BLE001
                    if attempt:
                        raise RuntimeError(f"Không tải được video Douyin: {str(e)[:200]}") from None
                    log(f"[xuất] tải Douyin lỗi ({str(e)[:120]}) → đọc lại link phát")
        if tiktok.is_tiktok(j.url):  # TikTok: trang bản iPhone + tải trong cùng phiên; hỏng mới dùng yt-dlp
            out = workdir / f"video_{height}p.mp4"
            if out.exists() and out.stat().st_size > 10_000:
                return out
            for attempt in range(2):
                try:
                    return await asyncio.to_thread(tiktok.download, j.url, out, prog)
                except Exception as e:  # noqa: BLE001
                    log(f"[xuất] tải TikTok kiểu iPhone lỗi ({str(e)[:120]})"
                        + (" → thử lại" if not attempt else " → thử yt-dlp"))
                    await asyncio.sleep(3)
        session = self.desk.sessions.pop(j.vid, None)
        for attempt in range(3):  # YouTube / TikTok hay trả 403, mạng rớt một nhịp → thử lại
            try:
                return await asyncio.to_thread(subs.download_video, j.url, workdir, height, audio.ffmpeg_exe(),
                                               prog, f"video_{height}p", session, self.desk._cookies(j.url))
            except Exception as e:  # noqa: BLE001
                if session:
                    session[1].close()
                    session = None
                if attempt == 2:
                    raise RuntimeError(f"Không tải được video: {str(e)[:200]}") from None
                log(f"[xuất] tải video lỗi ({str(e)[:120]}) → thử lại")
                await asyncio.sleep((3 if len(j.vid) == 11 else 8) * (attempt + 1))
        raise AssertionError("unreachable")

    async def _mux(self, j: Job, video: Path, voice: Path, out: Path, segs: list[Segment], total: float | None,
                   style: SubStyle, o: dict, until: float | None, lo: float) -> None:
        workdir = voice.parent
        ass = None
        if style.mode != "none":
            ass = workdir / "export.ass"
            shutil.copytree(bilingual.FONTS_DIR, workdir / "fonts", dirs_exist_ok=True)
            w, h = await asyncio.to_thread(audio.video_size, video)
            bilingual.write_ass(segs, ass, w, h, total, style)
        self._set(j, "Ghép giọng + đốt phụ đề" if ass else "Ghép giọng thuyết minh", lo, False)
        cmd, cwd = audio.mux_cmd(video, voice, out, float(o.get("orig", 1.0)), float(o.get("voice", 1.0)),
                                 bool(o.get("duck", True)), until, ass)
        cmd = [*cmd[:-1], "-progress", "pipe:1", "-nostats", cmd[-1]]
        length = until or total or 0
        tmp_out = out.with_suffix(".part.mp4")
        cmd[-1] = str(tmp_out)
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=cwd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
        try:
            assert proc.stdout is not None
            async for raw in proc.stdout:
                line = raw.decode(errors="ignore").strip()
                if line.startswith("out_time_us=") and length:
                    try:
                        t = int(line.split("=", 1)[1]) / 1e6
                    except ValueError:
                        continue
                    self._set(j, None, lo + (1 - lo) * min(1.0, t / length) * 0.99)
            err = (await proc.stderr.read()).decode(errors="ignore") if proc.stderr else ""
            if await proc.wait() != 0:
                raise RuntimeError(f"ffmpeg lỗi: {err.strip()[-300:]}")
        except asyncio.CancelledError:
            proc.kill()
            await proc.wait()
            tmp_out.unlink(missing_ok=True)
            raise
        tmp_out.replace(out)
        j.output = str(out)

    # --- offline: dịch trọn video một lượt
    async def _offline(self, j: Job) -> None:
        d = self.desk
        rt = d.runtime()
        if rt.translator is None:
            raise RuntimeError("Chưa cấu hình mô hình dịch (API key / model) — vào Cài đặt")
        o_ = j.opts
        style = SubStyle.from_dict(o_)
        until = float(o_.get("until") or 0) or None
        height = int(o_.get("height") or 720)
        want_lang = str(o_.get("lang") or "auto")
        src = str(o_.get("src") or "auto")  # auto: phụ đề YouTube nếu có, không thì Whisper | asr: luôn Whisper
        workdir = d.work / j.vid
        workdir.mkdir(parents=True, exist_ok=True)

        self._set(j, "Đọc thông tin video", 0.01, True)
        info = d.probe_cache.get(j.vid) or {}
        if "extractor_key" not in info:  # chưa Kiểm tra (vd bấm Làm lại sau khi mở lại app)
            if localvid.is_local(j.url):
                if not Path(j.url).is_file():
                    raise RuntimeError(f"Không thấy file video: {j.url} (đã bị xoá hoặc chuyển chỗ?)")
                info = await asyncio.to_thread(localvid.info, Path(j.url))
            elif douyin.is_douyin(j.url):
                info = await asyncio.to_thread(self.desk.douyin_info, j.url)
                self.desk.probe_cache[j.vid] = {**info, "_url": j.url}
            elif tiktok.is_tiktok(j.url):
                info = await asyncio.to_thread(tiktok.fetch_info, j.url)
            else:
                info = await asyncio.to_thread(subs.extract_info, j.url, self.desk._cookies(j.url))
        j.title = info.get("title") or j.title
        total = float(info.get("duration") or 0) or None
        if until:
            total = min(total, until) if total else until
        is_yt = (info.get("extractor_key") or "").lower().startswith("youtube")
        track = None
        if is_yt and src != "asr" and want_lang in ("auto", "en"):
            try:
                track = subs.pick_track(info)
            except RuntimeError:
                track = None

        video = None
        if track:  # phụ đề tiếng Anh có sẵn của YouTube
            lang, source = "en", "captions"
            self._set(j, "Lấy phụ đề tiếng Anh", 0.03, True)
            words = subs.parse_json3(await asyncio.to_thread(subs.download_json3, track[0]))
            if until:
                words = [w for w in words if w.start < until]
            chunks = chunk_words(words)
        else:  # không có phụ đề → tải video, nghe bằng Whisper
            source = "asr"
            c = d.cfg
            if not c.asr_url:
                raise RuntimeError("Video không có phụ đề — cần server Whisper (Cài đặt → Whisper)")
            video = await self._download(j, workdir, height, 0.02, 0.15)
            self._set(j, "Tách âm thanh", 0.15, True)
            flac = await asyncio.to_thread(asr.extract_audio, video, workdir / "asr.ogg", until)
            self._set(j, "Nghe giọng nói bằng Whisper", 0.16, True)
            cache = workdir / f"asr_{want_lang}{f'_{int(until)}' if until else ''}.json"
            result = json.loads(cache.read_text("utf-8")) if cache.exists() else None
            if not (result or {}).get("segments"):  # kết quả rỗng không lưu → Làm lại sẽ nghe lại
                result = await asr.transcribe(c.asr_url, c.asr_token, flac, want_lang)
                if result.get("segments"):
                    cache.write_text(json.dumps(result, ensure_ascii=False), "utf-8")
                else:
                    cache.unlink(missing_ok=True)
            lang = want_lang if want_lang != "auto" else (result.get("language") or "en")
            chunks = asr.to_chunks(result, lang)
            if total is None:
                total = float(result.get("duration") or 0) or None
            log(f"[asr] {j.vid}: {asr.LANG_NAMES.get(lang, lang)} · {len(chunks)} mẩu")
        compute_chunk_slots(chunks)
        if not chunks:
            if source == "asr":
                raise NoSpeech("Video chỉ có nhạc hoặc tiếng động, không có lời nói để thuyết minh.")
            raise RuntimeError("Phụ đề rỗng")
        if lang == "vi":
            raise RuntimeError("Video đã là tiếng Việt")
        style.lang = lang
        meta = {"title": j.title, "author": info.get("uploader") or info.get("channel") or "",
                "duration": float(info.get("duration") or 0) or total, "url": j.url,
                "thumbnail": thumb_of(info), "lang": lang, "source": source,
                "platform": info.get("extractor_key") or ""}
        (workdir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), "utf-8")

        self._set(j, f"Dịch {asr.LANG_NAMES.get(lang, lang)} → Việt ({len(chunks)} mẩu)", 0.22, True)
        segs = await rt.translator.translate_chunks(chunks, rt.o.sps, j.title, lang=lang)
        compute_slots(segs, total)

        o = replace(rt.o, until=until, max_height=height, lang=lang)
        tts_dir = workdir / "tts_cache"
        self._set(j, f"Sinh giọng thuyết minh ({len(segs)} câu)", 0.35, True)
        if o.tts == "omnivoice":
            try:
                await fit_segments_omni(segs, rt.translator, o, tts_dir)
            except (OmniVoiceError, aiohttp.ClientError, asyncio.TimeoutError) as e:
                j.note = f"OmniVoice lỗi ({str(e)[:120] or type(e).__name__}) → dùng giọng edge-tts"
                log(f"[xuất] {j.note}")
                await fit_segments(segs, rt.translator, replace(o, tts="edge"), tts_dir)
        else:
            await fit_segments(segs, rt.translator, o, tts_dir)

        track_ = place(segs, total, o.sr, o.gap)
        voice = workdir / "voice.wav"
        audio.write_wav(voice, track_, o.sr)
        write_srt(segs, workdir / "vi.srt")
        (workdir / "segments.json").write_text(json.dumps([s.to_json() for s in segs], ensure_ascii=False, indent=1),
                                               "utf-8")
        if video is None:
            video = await self._download(j, workdir, height, 0.60, 0.75)
        await self._mux(j, video, voice, self._out_path(j, style, until), segs, total, style, o_, until, 0.75)

    # --- export: dùng bản dịch + giọng đã có lúc xem trực tiếp
    async def _export(self, j: Job) -> None:
        d = self.desk
        o_ = j.opts
        style = SubStyle.from_dict(o_)
        height = int(o_.get("height") or 720)
        workdir = d.work / j.vid
        caps = library._read_json(workdir / "live/captions.json") or {}
        j.title = caps.get("title") or j.title
        total = float(caps.get("duration") or 0) or None

        self._set(j, "Đọc bản dịch đã lưu", 0.02, True)
        rows = await asyncio.to_thread(library.live_segments_with_audio, workdir / "live")
        if not rows:
            raise RuntimeError("Video này chưa có câu nào được thuyết minh lúc xem trực tiếp")
        sr = 24000
        segs = []
        for r, wav in rows:
            x = _wav_to_float(wav.read_bytes(), sr) if wav else np.zeros(0, np.float32)
            segs.append(Segment(id=r.get("id", 0), start=r["start"], end=r["end"], en=r.get("en", ""),
                                vi=r.get("vi", ""), audio=x, dur=len(x) / sr))
        until = float(o_.get("until") or 0) or None
        if o_.get("only_done"):
            last = max(s.end for s in segs) + 1.5
            until = min(until or last, last, total or last)
        if until and total:
            total = min(total, until)
        track = place(segs, total, sr, 0.08)
        voice = workdir / "voice_live.wav"
        audio.write_wav(voice, track, sr)
        video = await self._download(j, workdir, height, 0.05, 0.40)
        await self._mux(j, video, voice, self._out_path(j, style, until), segs, total, style, o_, until, 0.40)
