import numpy as np

from ytdub.models import Chunk, Segment, Word
from ytdub.pipeline import compute_slots, next_rate, place
from ytdub.segment import chunk_words, compute_chunk_slots, make_batches
from ytdub.subs import parse_json3, pick_track


def test_parse_json3_auto_words_and_tags():
    data = {
        "events": [
            {"tStartMs": 0, "dDurationMs": 5000, "segs": [{"utf8": "hi"}, {"utf8": " this", "tOffsetMs": 400}]},
            {"tStartMs": 2000, "dDurationMs": 100, "aAppend": 1, "segs": [{"utf8": "\n"}]},
            {"tStartMs": 3000, "dDurationMs": 1000, "segs": [{"utf8": "[Music]"}]},
            {"tStartMs": 5000, "dDurationMs": 2000, "segs": [{"utf8": "two words"}]},
        ]
    }
    words = parse_json3(data)
    assert [w.text for w in words] == ["hi", "this", "two", "words"]
    assert words[1].start == 0.4
    assert words[2].start == 5.0 and words[3].start == 6.0  # chia đều trong event


def test_pick_track_prefers_manual_then_orig():
    j = [{"ext": "vtt", "url": "v"}, {"ext": "json3", "url": "J"}]
    assert pick_track({"subtitles": {"en-US": j}, "automatic_captions": {"en": j}})[1] == "manual"
    info = {"subtitles": {}, "automatic_captions": {"en": [{"ext": "json3", "url": "A"}], "en-orig": j}}
    assert pick_track(info)[2] == "en-orig"


def test_chunk_words_breaks():
    ws = [Word(0.0, "hello"), Word(0.3, "world."), Word(0.6, "next"), Word(2.0, "after"), Word(2.2, ">>"),
          Word(2.4, "new")]
    cs = chunk_words(ws)
    assert [c.text for c in cs] == ["hello world.", "next", "after", "new"]
    assert cs[1].end == 0.6 + 0.5  # gap dài → end = start + 0.5
    many = [Word(i * 0.2, f"w{i}") for i in range(30)]
    assert [len(c.text.split()) for c in chunk_words(many, max_words=12)] == [12, 12, 6]


def test_make_batches_cut_at_sentence_end():
    cs = [Chunk(i, i * 1.0, i + 0.9, "a" if i != 44 else "end.") for i in range(130)]
    bs = make_batches(cs, target=50, slack=12)
    assert sum(len(b) for b in bs) == 130
    assert bs[0][-1].id == 44


def test_split_sentences_by_ends_and_cap_long():
    from ytdub.translate import split_sentences

    cs = [Chunk(i, i * 2.0, i * 2.0 + 1.8, f"w{i}") for i in range(20)]  # 40 s, không có chỗ hết câu nào
    cs[7].end = 14.0  # (ngừng 0.2 s → 1.8 s chỗ 7|8: chỗ ngừng dài nhất)
    cs[8].start, cs[8].end = 15.8, 17.6
    groups = split_sentences(cs, {2})
    assert [c.id for g in groups for c in g] == list(range(20))  # đủ, đúng thứ tự
    assert [c.id for c in groups[0]] == [0, 1, 2]
    assert all(g[-1].end - g[0].start <= 25.0 for g in groups)  # câu > 25 s bị tách


def test_sentence_ends_merges_overlapping_batches_and_falls_back():
    import asyncio

    from ytdub.translate import Translator

    cs = [Chunk(i, i * 1.0, i * 1.0 + 0.9, f"w{i}" + ("." if i == 150 else "")) for i in range(160)]
    seen = []

    class T(Translator):
        def __init__(self):
            pass

        async def _json(self, system, payload, sem=None):
            ids = [c["id"] for c in payload["chunks"]]
            seen.append((ids[0], ids[-1]))
            if 150 in ids:
                raise ValueError("LLM trả rác")  # lô cuối hỏng → đoán theo dấu câu
            return {"ends": [i for i in ids if i % 10 == 9] + [999]}

    ends = asyncio.run(T().sentence_ends(cs))
    assert len(seen) >= 2 and any(a > 0 and a < seen[0][1] for a, _ in seen[1:])  # lô sau thấy cả phần cuối lô trước
    assert {9, 19, 49}.issubset(ends) and 999 not in ends
    assert 150 in ends and 159 in ends  # lô hỏng: dấu chấm + chunk cuối
    assert 109 not in ends  # thuộc lô hỏng → không lấy từ lô trước


def test_slots_rate_and_place_drift():
    segs = [Segment(0, 0.0, 1.0, "a"), Segment(1, 1.5, 2.5, "b"), Segment(2, 5.0, 6.0, "c")]
    compute_slots(segs, total=10.0)
    assert [s.slot for s in segs] == [1.5, 3.5, 3.0]
    s = Segment(0, 0, 1, "x", slot=2.0, dur=2.6)
    assert next_rate(s, 35) == 33  # 100*1.3 - 100 + 3
    assert next_rate(Segment(0, 0, 1, "x", slot=1.0, dur=3.0), 35) == 35
    sr = 100
    for seg, d in zip(segs, [2.0, 1.0, 1.0], strict=True):
        seg.audio, seg.dur = np.ones(int(d * sr), np.float32), d
    track = place(segs, total=10.0, sr=sr, gap=0.1)
    assert segs[0].placed_at == 0.0
    assert abs(segs[1].placed_at - 2.1) < 1e-9  # câu 0 nói lố → câu 1 trôi
    assert segs[2].placed_at == 5.0  # khoảng lặng kéo về đúng mốc
    assert len(track) == 1000


def test_compute_chunk_slots():
    cs = [Chunk(0, 0.0, 0.8, "a"), Chunk(1, 2.0, 2.5, "b")]
    compute_chunk_slots(cs)
    assert cs[0].slot == 2.0 and cs[1].slot == 1.5


def test_synth_variants_change_rate_or_final_punct():
    from ytdub.audio import synth_variants

    vs = synth_variants("giữ nó.", 10)
    assert vs[0] == ("giữ nó.", 10)
    assert ("giữ nó", 10) in vs and ("giữ nó.", 12) in vs
    assert synth_variants("giữ nó", 0)[2] == ("giữ nó.", 0)


def test_fit_one_failed_sentence_does_not_kill_run(monkeypatch, tmp_path):
    import asyncio

    from ytdub import audio
    from ytdub.pipeline import Options, fit_segments

    async def fake_synth(text, voice, rate, cache_dir):
        if text == "hỏng":
            raise RuntimeError("1006")
        return tmp_path / "x.mp3"

    monkeypatch.setattr(audio, "synth", fake_synth)
    monkeypatch.setattr(audio, "decode", lambda p, sr: np.ones(sr, np.float32) * 0.5)
    segs = [Segment(0, 0.0, 1.0, "a", "được", slot=2.0), Segment(1, 2.0, 3.0, "b", "hỏng", slot=2.0)]
    asyncio.run(fit_segments(segs, None, Options(), tmp_path))
    assert segs[0].dur > 0 and not segs[0].tts_failed
    assert segs[1].tts_failed and segs[1].dur == 0


def test_fit_omni_forces_duration_only_when_over_slot(monkeypatch, tmp_path):
    import asyncio

    import ytdub.omnivoice as ov
    from ytdub.pipeline import Options, fit_segments_omni

    sr = 100
    calls = []

    class FakeEngine:
        def __init__(self, *a, **k):
            self.voice_id = "v"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *e):
            pass

        async def estimate(self, texts):
            return [{"ngắn": 1.0, "dài": 4.0, "lệch": 1.0}[t] for t in texts]

        async def synth(self, items):
            calls.append(items)
            real = {"ngắn": 1.0, "dài": 4.0, "lệch": 2.5}  # "lệch": ước 1 s nhưng đọc thật 2.5 s
            return [np.ones(int((d if d else real[t]) * sr), np.float32) * 0.5 for t, d in items]

    monkeypatch.setattr(ov, "OmniVoiceTTS", FakeEngine)
    segs = [Segment(0, 0, 1, "a", "ngắn", slot=2.0), Segment(1, 2, 3, "b", "dài", slot=3.2),
            Segment(2, 6, 7, "c", "lệch", slot=2.0), Segment(3, 9, 9.5, "d", "", slot=1.0)]
    asyncio.run(fit_segments_omni(segs, None, Options(sr=sr, max_rate=35, max_slow=0), tmp_path))
    assert calls[0] == [("ngắn", None), ("dài", 3.2), ("lệch", None)]  # tắt đọc chậm: chỉ câu tràn slot bị ép
    assert segs[1].rate == 25 and abs(segs[1].dur - 3.2) < 0.05
    assert calls[1] == [("lệch", 2.0)] and segs[2].rate == 25  # ước lệch → sinh lại đúng slot
    assert segs[3].dur == 0

    # mặc định (max_slow 25): câu ngắn hẳn so với slot → đọc chậm lại tối đa 25 % (≤ 90 % slot) cho đỡ im lặng
    calls.clear()
    segs = [Segment(0, 0, 1, "a", "ngắn", slot=2.0), Segment(1, 2, 3, "b", "dài", slot=3.2),
            Segment(2, 6, 7, "c", "lệch", slot=1.3)]
    asyncio.run(fit_segments_omni(segs, None, Options(sr=sr, max_rate=35), tmp_path))
    assert [t for t, _ in calls[0]] == ["ngắn", "dài", "lệch"]
    assert np.allclose([d for _, d in calls[0]], [1.25, 3.2, 1.17])
    assert segs[0].rate == -20 and abs(segs[0].dur - 1.25) < 0.05
    assert segs[2].rate == -15 and segs[2].dur <= 1.3  # trần 90 % slot


def test_bilingual_ass_vi_above_en_bold_bigger_no_overlap(tmp_path):
    from ytdub.bilingual import timings, write_ass

    segs = [
        Segment(id=0, start=0.0, end=3.0, en="hello {world}", vi="xin chào", dur=3.4, placed_at=0.0),
        Segment(id=1, start=3.2, end=3.3, en="ok", vi="được", dur=0.4, placed_at=3.5),
        Segment(id=2, start=9.0, end=10.0, en="bye", vi="", dur=0.0, placed_at=9.0),
    ]
    t = timings(segs, total=9.5)
    assert all(a < b for a, b in t)
    assert all(t[i][1] <= t[i + 1][0] for i in range(len(t) - 1))  # không câu nào đè câu sau
    assert t[1][1] - t[1][0] >= 0.8 - 1e-9  # câu ngắn vẫn hiện đủ lâu để đọc
    assert t[2][1] <= 9.5

    p = tmp_path / "bi.ass"
    write_ass(segs, p, 1280, 720)
    ev = [ln for ln in p.read_text("utf-8").splitlines() if ln.startswith("Dialogue:")]
    assert len(ev) == 3
    vi_part, en_part = ev[0].split("\\N")
    assert "\\b1" in vi_part and "xin chào" in vi_part
    assert "\\b0" in en_part and "hello (world)" in en_part  # { } không lọt vào ASS
    vi_fs = int(vi_part.split("\\fs")[1].split("\\")[0])
    en_fs = int(en_part.split("\\fs")[1].split("\\")[0])
    assert vi_fs > en_fs
    assert "\\N" not in ev[2] and "bye" in ev[2]  # thiếu bản dịch → chỉ dòng Anh


def test_live_windows_cover_all_first_shorter_cut_at_sentence_end():
    from ytdub.live import make_windows

    chunks, t = [], 0.0
    for i in range(60):  # 60 mẩu × 2 s, cứ 4 mẩu có một dấu chấm hết câu
        chunks.append(Chunk(id=i, start=t, end=t + 1.8, text=f"word {i}" + ("." if i % 4 == 3 else "")))
        t += 2.0
    ws = make_windows(chunks)
    assert [c.id for w in ws for c in w] == list(range(60))  # đủ, đúng thứ tự, không trùng
    first = ws[0][-1].end - ws[0][0].start
    assert 6 <= first <= 18  # cửa sổ đầu ~12 s → xem từ đầu chờ warmup ít
    for w in ws[1:-1]:
        assert 15 <= w[-1].end - w[0].start <= 36
    for w in ws[:-1]:
        assert w[-1].text.endswith(".")  # cắt ở chỗ hết câu


def test_live_server_rejects_web_origin():
    import asyncio
    from pathlib import Path

    from aiohttp.test_utils import TestClient, TestServer

    from ytdub.live import make_app
    from ytdub.pipeline import Options

    async def run():
        async with TestClient(TestServer(make_app(None, Options(), Path("work")))) as c:
            ok = await c.get("/api/health", headers={"Origin": "chrome-extension://abc"})
            bad = await c.get("/api/health", headers={"Origin": "https://evil.example"})
            vid = await c.get("/api/state?v=../../etc")
            return ok.status, bad.status, vid.status

    assert asyncio.run(run()) == (200, 403, 400)


def test_live_rewatch_restores_from_disk_without_llm_or_tts(tmp_path, monkeypatch):
    import asyncio

    from ytdub import live
    from ytdub.pipeline import Options

    words = [Word(i * 0.5, f"w{i}" + ("." if i % 8 == 7 else "")) for i in range(160)]  # 80 s
    calls = {"llm": 0, "tts": 0}

    async def fake_captions(self):
        self.title, self.total = "t", 80.0
        return words, "auto", "en"

    class FakeTranslator:
        async def sentence_ends(self, chunks, title=""):
            return {c.id for c in chunks if c.text.endswith(".")}

        async def translate_chunks(self, chunks, sps, title, ends=None, context=None):
            assert all(c.id in ends for c in chunks[-1:])  # cửa sổ luôn kết thúc ở chỗ hết câu
            calls["llm"] += 1
            return [Segment(id=i, start=c.start, end=c.end, en=c.text, vi="xin chào " + c.text)
                    for i, c in enumerate(chunks)]

    async def fake_fit(segs, translator, o, tts_dir):
        calls["tts"] += 1
        for s in segs:
            s.audio, s.dur = np.full(2400, 0.1, np.float32), 0.1

    monkeypatch.setattr(live.LiveVideo, "_captions", fake_captions)
    monkeypatch.setattr(live, "fit_segments", fake_fit)

    async def watch():
        v = live.LiveVideo("abc", FakeTranslator(), Options(tts="edge"), tmp_path)
        for _ in range(200):
            if v.windows and all(w.state == "done" for w in v.windows):
                break
            await asyncio.sleep(0.01)
        st = v.state()
        v.task.cancel()
        return st

    first = asyncio.run(watch())
    used = dict(calls)
    assert used["llm"] > 0 and all(w["state"] == "done" for w in first["windows"])
    second = asyncio.run(watch())
    assert calls == used  # xem lại: không gọi LLM / TTS lần nào
    assert second["segments"] == first["segments"]


def test_usage_log_per_day_and_total(tmp_path):
    import json as _json
    from datetime import date

    from ytdub.usage import UsageLog

    log = UsageLog(tmp_path / "u.jsonl", "qwen3.8-flash", price_in=0.15, price_out=0.47)
    rows = [
        {"ts": 1, "day": "2026-11-29", "model": "m", "in": 1000, "out": 500, "usd": 0.000385},
        {"ts": 2, "day": "2026-12-01", "model": "m", "in": 2_000_000, "out": 1_000_000, "usd": 0.77},
        {"ts": 3, "day": "2026-12-01", "cache": 1},
    ]
    (tmp_path / "u.jsonl").write_text("".join(_json.dumps(r) + "\n" for r in rows) + '{"ts": 4, "day"')  # dòng ghi dở
    s = log.summary(days=3, today=date(2026, 12, 1))
    assert [d["day"] for d in s["days"]] == ["2026-12-01", "2026-11-30", "2026-11-29"]
    assert s["days"][0] == {"day": "2026-12-01", "calls": 1, "cache_hits": 1, "tokens_in": 2_000_000,
                            "tokens_out": 1_000_000, "usd": 0.77}
    assert s["days"][1]["calls"] == 0 and s["since"] == "2026-11-29"
    assert s["total"]["tokens_in"] == 2_001_000 and abs(s["total"]["usd"] - 0.770385) < 1e-9

    log2 = UsageLog(tmp_path / "v.jsonl", "m", price_in=0.15, price_out=0.47)
    log2.record(1_000_000, 1_000_000)  # tiền tính theo giá lúc gọi
    log2.cache_hit()
    t = log2.summary(days=1)["total"]
    assert t["usd"] == 0.62 and t["calls"] == 1 and t["cache_hits"] == 1


def test_live_captions_from_extension_token_and_fallback(tmp_path, monkeypatch):
    import asyncio

    from aiohttp.test_utils import TestClient, TestServer

    from ytdub import live
    from ytdub.pipeline import Options

    async def blocked(self):  # VPS: YouTube chặn yt-dlp
        raise RuntimeError("Sign in to confirm you're not a bot")

    async def no_work(self):  # chỉ kiểm phần lấy phụ đề, không dịch
        return None

    monkeypatch.setattr(live.LiveVideo, "_ytdlp_captions", blocked)
    monkeypatch.setattr(live.LiveVideo, "_worker", no_work)
    monkeypatch.setattr(live, "CLIENT_CAPTIONS_WAIT", 2.0)
    json3 = {"events": [{"tStartMs": 0, "dDurationMs": 2000, "segs": [{"utf8": "hello world."}]}]}
    auth = {"Authorization": "Bearer secret-token-123456"}

    async def run():
        class Stub:
            usage_log = None

            async def sentence_ends(self, chunks, title=""):
                return {chunks[-1].id}

        app = live.make_app(Stub(), Options(), tmp_path, token="secret-token-123456")
        async with TestClient(TestServer(app)) as c:
            assert (await c.get("/api/state?v=abc")).status == 401  # thiếu token
            st = await (await c.get("/api/state?v=abc", headers=auth)).json()
            assert st["status"] == "need_captions"
            r = await c.post("/api/captions?v=abc", json={"title": "T", "duration": 3, "kind": "auto", "lang": "en",
                                                         "json3": json3}, headers=auth)
            assert r.status == 200
            for _ in range(50):
                st = await (await c.get("/api/state?v=abc", headers=auth)).json()
                if st["status"] != "need_captions":
                    break
                await asyncio.sleep(0.05)
            ok = st
            await c.post("/api/captions?v=xyz", json={"error": "Video không có phụ đề tiếng Anh"}, headers=auth)
            for _ in range(50):
                st = await (await c.get("/api/state?v=xyz", headers=auth)).json()
                if st["status"] == "error":
                    break
                await asyncio.sleep(0.05)
            return ok, st

    ok, bad = asyncio.run(run())
    assert ok["status"] == "ready" and ok["title"] == "T" and len(ok["windows"]) == 1
    assert (tmp_path / "abc" / "live" / "captions.json").exists()  # lần sau không cần gửi lại
    assert bad["status"] == "error" and "không có phụ đề" in bad["error"] and "not a bot" in bad["error"]


def test_live_lookahead_limit_and_stops_when_tab_closed(tmp_path, monkeypatch):
    import asyncio
    import time

    from ytdub import live
    from ytdub.pipeline import Options

    async def idle(self):
        return None

    monkeypatch.setattr(live.LiveVideo, "_run", idle)

    async def run():
        out = {}
        for la in (0.0, 120.0, 300.0):
            v = live.LiveVideo("abc", None, Options(), tmp_path, lookahead=la)
            v.windows = [live.Window(k, [], k * 25.0, (k + 1) * 25.0) for k in range(40)]  # video ~17 phút
            for w in v.windows[:12]:
                w.state = "done"  # đã làm tới 300 s
            v.playhead = 100.0  # đang pause ở giây 100
            nxt = v._next_window()
            out[la] = nxt.start if nxt else None
            v.last_seen = time.time() - 300  # đóng tab 5 phút
            out[f"{la}-away"] = v._next_window()
        return out

    out = asyncio.run(run())
    assert out[0.0] == 300.0  # mặc định: pause vẫn làm tiếp phía sau, đoạn gần nhất trước
    assert out[120.0] is None  # --lookahead 120: đã đi trước đủ 2 phút → chờ
    assert out[300.0] == 300.0  # mặc định 5 phút: pause ở 100 s vẫn làm tiếp tới ~400 s
    assert out["0.0-away"] is None and out["120.0-away"] is None
