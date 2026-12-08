import asyncio
import json

from aiohttp.test_utils import TestClient, TestServer


def _fake_video(work, vid="abcdefghijk"):
    live = work / vid / "live"
    (live / "w000_aaaa").mkdir(parents=True)
    (live / "w001_bbbb").mkdir()
    (live / "captions.json").write_text(json.dumps({"title": "Demo", "duration": 20, "kind": "auto", "lang": "en",
                                                     "json3": {}}))
    seg = lambda i, s, e: {"id": i, "start": s, "end": e, "slot": e - s, "en": f"hello {i}", "vi": f"xin chào {i}",  # noqa: E731
                           "rate": 0, "dur": 1.0, "placed_at": 0}
    (live / "w000_aaaa/segs.json").write_text(json.dumps([seg(0, 0, 4), seg(1, 4, 9)]))
    (live / "w001_bbbb/segs.json").write_text(json.dumps([seg(1000, 10, 15)]))
    return vid


def test_library_summary_transcript_export_delete(tmp_path):
    from ytdub.desktop import library

    work = tmp_path / "work"
    vid = _fake_video(work)
    (work / "not a video").mkdir()
    items = library.list_videos(work, tmp_path / "out")
    assert [x["id"] for x in items] == [vid]
    x = items[0]
    assert x["title"] == "Demo" and x["sentences"] == 3 and x["source"] == "live" and 0.7 < x["progress"] <= 1
    tr = library.transcript(work, vid)
    assert [s["vi"] for s in tr["segments"]] == ["xin chào 0", "xin chào 1", "xin chào 1000"]
    assert tr["segments"][0]["show"][0] == 0  # placed_at = 0 của bản live không kéo mốc hiện về 0 sai
    ext, srt = library.export(tr, "srt_bi", "Demo")
    assert ext == ".bi.srt" and "00:00:10,000 -->" in srt and "xin chào 1000\nhello 1000" in srt
    assert library.export(tr, "txt", "Demo")[1].startswith("Demo\n\n[0:00] xin chào 0")
    assert library.delete(work, vid) > 0 and not (work / vid).exists()


def test_config_update_keeps_secret_and_public_hides_it(tmp_path, monkeypatch):
    monkeypatch.setenv("YTDUB_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("DASHSCOPE_API_KEY=sk-secret-1234\nOMNIVOICE_URL=http://x:8000/\n")
    from ytdub.desktop import config

    c, first = config.load()
    assert first and c.api_key == "sk-secret-1234" and c.tts == "omnivoice" and c.data_dir == str(tmp_path)
    c.update({"api_key": "", "model": "qwen-plus", "port": "8800"})
    assert c.api_key == "sk-secret-1234" and c.model == "qwen-plus" and c.port == 8800
    pub = c.public()
    assert "api_key" not in pub and pub["api_key_set"] and pub["api_key_hint"] == "…1234"
    config.save(c)
    again, first2 = config.load()
    assert not first2 and again.model == "qwen-plus"


def test_admin_api_needs_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("YTDUB_CONFIG_DIR", str(tmp_path / "cfg"))
    from ytdub.desktop import config
    from ytdub.desktop.server import Desktop

    c = config.AppConfig(data_dir=str(tmp_path))
    _fake_video(tmp_path / "work")

    async def run():
        d = Desktop(c, False, "s" * 24)
        async with TestClient(TestServer(d.app)) as cl:
            no = await cl.get("/api/admin/library")
            ui = await cl.get("/app/")
            ok = await cl.get("/api/admin/library", headers={"X-Ytdub-Admin": "s" * 24})
            items = (await ok.json())["items"]
            web = await cl.get("/api/health", headers={"Origin": "https://evil.example"})
            st = await cl.get("/api/state?v=abcdefghijk")  # chưa có API key → báo rõ, không chạy
            return no.status, ui.status, ok.status, len(items), web.status, st.status

    assert asyncio.run(run()) == (403, 200, 200, 1, 403, 503)


def test_sub_style_modes_and_video_id(tmp_path):
    from ytdub.bilingual import SubStyle, write_ass
    from ytdub.desktop.jobs import video_id
    from ytdub.models import Segment

    segs = [Segment(id=0, start=0, end=2, en="hello there", vi="xin chào")]
    for mode, has_vi, has_en in (("bi", True, True), ("vi", True, False), ("en", False, True), ("none", False, False)):
        p = tmp_path / f"{mode}.ass"
        write_ass(segs, p, 1280, 720, None, SubStyle(mode=mode, size=150, pos=10, box=True))
        txt = p.read_text("utf-8")
        assert ("xin chào" in txt) == has_vi and ("hello there" in txt) == has_en
    big = (tmp_path / "vi.ass").read_text("utf-8")
    assert "\\fs60\\" in big and ",3," in big  # 720 * 0.056 * 1.5 ≈ 60; BorderStyle 3 = hộp nền
    st = SubStyle.from_dict({"sub": "xx", "size": 999, "pos": 0})
    assert (st.mode, st.size, st.pos) == ("bi", 200, 1)
    assert video_id("https://youtu.be/dQw4w9WgXcQ?t=3") == "dQw4w9WgXcQ"
    assert video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=x") == "dQw4w9WgXcQ"
    assert video_id("https://www.youtube.com/shorts/abcdefghijk") == "abcdefghijk"
    assert video_id("not a link") is None


def test_live_segments_with_audio_picks_latest_window(tmp_path):
    import os

    from ytdub.desktop import library

    live = tmp_path / "live"
    for name, vi, mt in (("w000_old", "cũ", 100), ("w000_new", "mới", 200)):
        (live / name).mkdir(parents=True)
        (live / name / "segs.json").write_text(json.dumps([{"id": 0, "start": 0, "end": 1, "en": "a", "vi": vi}]))
        (live / name / "0.wav").write_bytes(b"x")
        os.utime(live / name / "segs.json", (mt, mt))
    rows = library.live_segments_with_audio(live)
    assert [r[0]["vi"] for r in rows] == ["mới"] and rows[0][1].name == "0.wav"


def test_asr_chunks_cjk_wrap_and_prompts():
    from ytdub.asr import to_chunks
    from ytdub.bilingual import wrap_cjk
    from ytdub.desktop.jobs import source_id
    from ytdub.translate import SYSTEM_TRANSLATE, for_lang, join_text

    w = lambda t, a, b: {"word": t, "start": a, "end": b}  # noqa: E731
    res = {"segments": [
        {"start": 0, "end": 3, "text": "今天我们来看看,房子怎么建。",
         "words": [w("今天", 0, .4), w("我们", .4, .8), w("来看看,", .8, 1.4), w("房子", 1.5, 1.9), w("怎么", 1.9, 2.3),
                   w("建。", 2.3, 2.8)]},
        {"start": 4, "end": 5, "text": "首先", "words": [w("首先", 4, 4.6)]},
    ]}
    ch = to_chunks(res, "zh")
    assert [c.text for c in ch] == ["今天我们来看看,房子怎么建。", "首先"]  # < 10 chữ: không cắt ở dấu phẩy; cắt ở 。và hết đoạn
    assert join_text(["你好", "世界"], "zh") == "你好世界" and join_text(["a", "b"]) == "a b"
    assert for_lang(SYSTEM_TRANSLATE, "en") == SYSTEM_TRANSLATE  # tiếng Anh giữ nguyên prompt → cache cũ còn dùng
    zh = for_lang(SYSTEM_TRANSLATE, "zh")
    assert "tiếng Trung sang tiếng Việt" in zh and "Hán Việt" in zh
    lines = wrap_cjk("一二三四五六七八九十，一二三四五六七八九十一二三", 12).split("\\N")
    assert len(lines) == 3 and all(len(x) <= 12 for x in lines)
    assert source_id({"id": "6718335390845095173", "extractor_key": "TikTok"}) == "tt-6718335390845095173"
    assert source_id({"id": "dQw4w9WgXcQ", "extractor_key": "Youtube"}) == "dQw4w9WgXcQ"
