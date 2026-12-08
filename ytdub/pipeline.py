"""Khớp giọng thuyết minh vào khung thời gian.

Mỗi câu có slot = từ lúc nó bắt đầu tới lúc câu sau bắt đầu (được mượn khoảng lặng giữa hai câu).
  1. TTS tốc độ +0%, cắt khoảng lặng hai đầu, đo độ dài thật.
  2. Câu dài hơn slot quá shorten_ratio → nhờ LLM rút gọn (một lần gọi theo lô), TTS lại.
  3. Câu vẫn dài hơn slot → TTS lại với rate +X% (edge-tts tự đọc nhanh, tự nhiên hơn kéo nhanh audio), tối đa max_rate.
  4. Đặt từng câu đúng mốc start; nếu câu trước còn đang nói thì lùi lại sau nó (trôi), khoảng lặng kế tiếp sẽ kéo về.
"""

from __future__ import annotations

import asyncio
import json
import math
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import audio, bilingual, subs
from .models import Segment
from .segment import chunk_words, compute_chunk_slots
from .translate import Translator


@dataclass
class Options:
    voice: str = "vi-VN-HoaiMyNeural"
    sps: float = 4.0  # âm tiết / giây giọng edge-tts ở rate +0% (đo HoaiMy ≈ 4.0)
    max_rate: int = 35  # trần tăng tốc edge-tts (%)
    max_slow: int = 25  # (OmniVoice) câu ngắn hơn câu gốc → đọc chậm lại tối đa bấy nhiêu % để lấp gần kín
    fill: float = 0.9  # (OmniVoice) lấp tới bấy nhiêu phần thời lượng câu gốc khi đọc chậm lại
    shorten_ratio: float = 1.3  # dài hơn slot bao nhiêu lần thì nhờ LLM rút gọn
    sr: int = 24000
    tts_concurrency: int = 2  # edge-tts dễ từ chối khi gọi dồn
    gap: float = 0.08  # khoảng nghỉ tối thiểu giữa hai câu khi bị trôi
    until: float | None = None  # chỉ làm N giây đầu (thử nhanh, đỡ tốn)
    max_height: int = 720
    orig_volume: float = 1.0
    voice_volume: float = 1.0
    duck: bool = True
    video: bool = True
    tts: str = "edge"  # edge | omnivoice
    omni_url: str = ""
    omni_token: str = ""
    subs: bool = True  # đốt phụ đề song ngữ (Việt trên, Anh dưới) vào hình
    lang: str = "en"  # ngôn ngữ gốc của video (en: phụ đề YouTube; khác: nghe bằng Whisper)


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def compute_slots(segs: list[Segment], total: float | None) -> None:
    for i, s in enumerate(segs):
        if i + 1 < len(segs):
            nxt = segs[i + 1].start
        else:
            nxt = s.end + 2.0 if not total else min(s.end + 2.0, max(total, s.end))
        s.slot = max(nxt - s.start, 0.4)


def next_rate(seg: Segment, max_rate: int) -> int:
    """Rate cần để dur co về slot, giả định độ dài tỉ lệ nghịch với (100 + rate)."""
    need = math.ceil((100 + seg.rate) * seg.dur / seg.slot - 100) + 3
    return max(seg.rate + 1, min(max_rate, need))


async def fit_segments(segs: list[Segment], translator: Translator | None, o: Options, tts_dir: Path) -> None:
    sem = asyncio.Semaphore(o.tts_concurrency)

    async def render(s: Segment, rate: int) -> None:
        if not s.vi.strip():
            s.audio, s.dur, s.rate = np.zeros(0, np.float32), 0.0, rate
            return
        async with sem:
            try:
                path = await audio.synth(s.vi, o.voice, rate, tts_dir)
            except Exception as e:  # một câu hỏng không được làm hỏng cả video; chạy lại lệnh sẽ thử lại câu đó
                keep = s.audio is not None and len(s.audio) > 0  # đã có bản đọc trước (rate thấp hơn) → giữ bản đó
                log(f"[tts] ! câu {s.id} ({s.start:.1f}s) edge-tts hỏng sau mọi lần thử ({type(e).__name__}),"
                    f" {'giữ bản đọc trước' if keep else 'để im lặng'}")
                if not keep:
                    s.audio, s.dur, s.rate, s.tts_failed = np.zeros(0, np.float32), 0.0, rate, True
                return
        x = audio.trim_silence(await asyncio.to_thread(audio.decode, path, o.sr), o.sr)
        s.audio, s.dur, s.rate, s.tts_failed = x, len(x) / o.sr, rate, False

    log(f"[tts] {len(segs)} câu, rate +0%")
    await asyncio.gather(*(render(s, 0) for s in segs))

    long = [s for s in segs if s.dur > s.slot * o.shorten_ratio]
    if long and translator:
        log(f"[fit] {len(long)} câu dài hơn slot > {o.shorten_ratio}x → nhờ LLM rút gọn")
        await translator.shorten(long, o.sps, lang=o.lang)
        await asyncio.gather(*(render(s, 0) for s in long if s.shortened))

    for _ in range(2):
        over = [s for s in segs if s.dur > s.slot and s.rate < o.max_rate]
        if not over:
            break
        log(f"[fit] {len(over)} câu còn dài hơn slot → tăng tốc edge-tts")
        await asyncio.gather(*(render(s, next_rate(s, o.max_rate)) for s in over))


async def fit_segments_omni(segs: list[Segment], translator: Translator | None, o: Options, tts_dir: Path) -> None:
    """OmniVoice ép được đúng độ dài câu (duration) → khớp slot ngay lần sinh đầu, không cần đọc thử.

    1. Hỏi server độ dài đọc tự nhiên của từng câu (không tốn GPU).
    2. Câu dài hơn slot quá shorten_ratio → LLM rút gọn trước khi sinh.
    3. Câu vừa slot → đọc tự nhiên; câu dài hơn → ép duration = slot (tối đa nhanh hơn max_rate %).
    4. Ước lượng lệch (câu đọc tự nhiên vẫn tràn slot) → sinh lại một lần với duration ép.
    """
    from .omnivoice import OmniVoiceTTS

    def target(s: Segment, natural: float) -> float | None:
        if natural <= s.slot:
            # ngắn hơn hẳn câu gốc (giọng mẫu đọc nhanh / bản dịch gọn) → đọc chậm lại tối đa max_slow % cho lấp
            # gần kín thời lượng, đỡ cảnh nói xong rồi im 2–3 s chờ hình
            t = min(s.slot * o.fill, natural * (1 + o.max_slow / 100))
            if t - natural < 0.15:
                return None
            s.rate = round((natural / t - 1) * 100)  # âm = chậm lại
            return t
        t = max(s.slot, natural / (1 + o.max_rate / 100))
        s.rate = round((natural / t - 1) * 100)
        return t

    async with OmniVoiceTTS(o.omni_url, o.omni_token, tts_dir, o.sr) as eng:
        live = [s for s in segs if s.vi.strip()]
        for s in segs:
            if not s.vi.strip():
                s.audio, s.dur = np.zeros(0, np.float32), 0.0
        est = dict(zip((s.id for s in live), await eng.estimate([s.vi for s in live]), strict=True))
        log(f"[tts] omnivoice (giọng {eng.voice_id}) · {len(live)} câu")

        long = [s for s in live if est[s.id] and est[s.id] > s.slot * o.shorten_ratio]
        if long and translator:
            log(f"[fit] {len(long)} câu dài hơn slot > {o.shorten_ratio}x → nhờ LLM rút gọn")
            await translator.shorten(long, o.sps, lang=o.lang)
            redo = [s for s in long if s.shortened]
            est.update(zip((s.id for s in redo), await eng.estimate([s.vi for s in redo]), strict=True))

        for s in live:
            s.rate = 0
        durs = [target(s, est[s.id]) if est[s.id] else None for s in live]
        log(f"[fit] {sum(s.rate > 0 for s in live)} câu đọc nhanh hơn cho vừa slot · "
            f"{sum(s.rate < 0 for s in live)} câu đọc chậm lại cho lấp thời lượng")
        for s, x in zip(live, await eng.synth([(s.vi, d) for s, d in zip(live, durs, strict=True)]), strict=True):
            s.audio = audio.trim_silence(x, o.sr)
            s.dur = len(s.audio) / o.sr

        over = [s for s in live if s.dur > s.slot + 0.05 and 0 <= s.rate < o.max_rate]
        if over:
            log(f"[fit] {len(over)} câu ước lượng lệch, còn tràn slot → sinh lại với độ dài ép")
            natural = {s.id: s.dur * (1 + s.rate / 100) for s in over}
            redo = [(s.vi, target(s, natural[s.id])) for s in over]
            for s, x in zip(over, await eng.synth(redo), strict=True):
                s.audio = audio.trim_silence(x, o.sr)
                s.dur = len(s.audio) / o.sr


VOICE_SAMPLES = [
    "Xin chào các bạn, hôm nay chúng ta sẽ tìm hiểu cách hệ thống này hoạt động.",
    "Đầu tiên, dữ liệu được gửi lên máy chủ và xử lý theo từng phần nhỏ.",
    "Kết quả cho thấy tốc độ tăng gần gấp đôi so với cách làm cũ.",
    "Nếu bạn chưa thấy tính năng này, hãy cập nhật lên phiên bản mới nhất.",
    "Điều quan trọng là phải kiểm tra kỹ trước khi đưa vào sử dụng thực tế.",
    "Vậy tại sao cách này lại hiệu quả đến vậy?",
]


async def omni_voice_sps(o: Options, cache: Path) -> float:
    """Tốc độ đọc tự nhiên (âm tiết / giây) của giọng OmniVoice đang chạy: sinh thật vài câu mẫu, cắt lặng, đo.
    OmniVoice bắt chước cả nhịp nói của giọng mẫu (giọng mẫu đọc nhanh → ~5 âm tiết/giây) — dùng 4.0 cố định thì LLM
    dịch quá ngắn, giọng nói xong sớm 2–3 s rồi im chờ câu sau. Kết quả lưu theo voice_id ở `cache` (json)."""
    from .omnivoice import OmniVoiceTTS

    known = json.loads(cache.read_text("utf-8")) if cache.exists() else {}
    async with OmniVoiceTTS(o.omni_url, o.omni_token, cache.parent / "voice_cal", o.sr) as eng:
        if eng.voice_id in known:
            return known[eng.voice_id]
        waves = await eng.synth([(t, None) for t in VOICE_SAMPLES])
        secs = sum(len(audio.trim_silence(x, o.sr)) for x in waves) / o.sr
        sps = round(sum(len(t.split()) for t in VOICE_SAMPLES) / secs, 2)
        known[eng.voice_id] = sps
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(known), "utf-8")
    return sps


def place(segs: list[Segment], total: float | None, sr: int, gap: float = 0.08) -> np.ndarray:
    end = max([s.start + s.dur for s in segs] + [0.0]) + 1.0
    length = total if total else end
    track = np.zeros(int(max(length, end) * sr) + 1, np.float32)
    cursor = 0.0
    for s in segs:
        t = max(s.start, cursor)
        s.placed_at = t
        i = int(t * sr)
        track[i : i + len(s.audio)] += s.audio
        cursor = t + s.dur + gap
    return track[: int(length * sr)] if total else track


def stats(segs: list[Segment]) -> str:
    if not segs:
        return "0 câu"
    drifts = [s.placed_at - s.start for s in segs]
    sped = [s.rate for s in segs if s.rate > 0]
    failed = sum(s.tts_failed for s in segs)
    return (
        f"{len(segs)} câu · rút gọn {sum(s.shortened for s in segs)} · tăng tốc {len(sped)}"
        f"{f' (tb +{sum(sped) / len(sped):.0f}%, max +{max(sped)}%)' if sped else ''}"
        f" · trôi > 0.3s: {sum(d > 0.3 for d in drifts)} · trôi max {max(drifts):.2f}s"
        + (f" · ! {failed} câu edge-tts hỏng (im lặng) — chạy lại lệnh để thử lại" if failed else "")
    )


def _ts(t: float) -> str:
    ms = round(t * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(segs: list[Segment], path: Path) -> None:
    lines = []
    for n, s in enumerate((s for s in segs if s.vi.strip()), 1):
        lines += [str(n), f"{_ts(s.placed_at)} --> {_ts(s.placed_at + max(s.dur, 0.5))}", s.vi, ""]
    path.write_text("\n".join(lines), "utf-8")


async def dub(
    url: str, out: Path, workdir: Path, translator: Translator, o: Options, info: dict | None = None
) -> Path:
    workdir.mkdir(parents=True, exist_ok=True)
    if info is None:
        log("[subs] đọc thông tin video…")
        info = await asyncio.to_thread(subs.extract_info, url)
    total = float(info.get("duration") or 0) or None
    if o.until:
        total = min(total, o.until) if total else o.until
    track_url, kind, lang = subs.pick_track(info)
    words = subs.parse_json3(await asyncio.to_thread(subs.download_json3, track_url))
    if o.until:
        words = [w for w in words if w.start < o.until]
    chunks = chunk_words(words)
    compute_chunk_slots(chunks)
    log(f"[subs] {info.get('title')!r} · phụ đề {kind} ({lang}) · {len(words)} từ → {len(chunks)} mẩu")
    if not chunks:
        raise RuntimeError("Phụ đề rỗng.")

    log("[llm] gom câu + dịch…")
    segs = await translator.translate_chunks(chunks, o.sps, info.get("title") or "")
    compute_slots(segs, total)
    log(f"[llm] {len(segs)} câu")

    fit = fit_segments_omni if o.tts == "omnivoice" else fit_segments
    await fit(segs, translator, o, workdir / "tts_cache")
    track = place(segs, total, o.sr, o.gap)
    voice_wav = workdir / "voice.wav"
    audio.write_wav(voice_wav, track, o.sr)
    write_srt(segs, workdir / "vi.srt")
    (workdir / "segments.json").write_text(
        json.dumps([s.to_json() for s in segs], ensure_ascii=False, indent=1), "utf-8"
    )
    u = translator.usage
    log(f"[fit] {stats(segs)}")
    log(f"[llm] {u['calls']} lần gọi · {u['prompt_tokens']} token vào · {u['completion_tokens']} token ra"
        f" · cache {u['cache_hits']}")

    if not o.video:
        return voice_wav
    log("[video] tải video…")
    ff = audio.ffmpeg_exe()
    video = await asyncio.to_thread(subs.download_video, url, workdir, o.max_height, ff)
    ass = None
    if o.subs:
        ass = workdir / "bilingual.ass"
        shutil.copytree(bilingual.FONTS_DIR, workdir / "fonts", dirs_exist_ok=True)
        w, h = audio.video_size(video)
        bilingual.write_ass(segs, ass, w, h, total)
        log(f"[video] ghép giọng + đốt phụ đề song ngữ ({w}x{h}, mã hoá lại hình)…")
    else:
        log("[video] ghép giọng thuyết minh…")
    await asyncio.to_thread(
        audio.mux, video, voice_wav, out, o.orig_volume, o.voice_volume, o.duck, o.until, ass
    )
    return out
