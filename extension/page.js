// Chạy trong chính trang YouTube (world MAIN, trước script của YouTube): lấy phụ đề tiếng Anh NGAY TRONG CHROME của
// người xem — IP nhà + phiên YouTube thật — rồi đưa cho content.js gửi lên server. Server đặt trên VPS gọi YouTube
// (yt-dlp) hay bị chặn "Sign in to confirm you're not a bot"; link phụ đề không kèm token `pot` thì YouTube trả rỗng.
// Cách lấy: nhớ link /api/timedtext (có `pot`) mà player tự gọi; chưa có thì bật CC một thoáng cho player gọi, rồi
// tải lại đúng link đó với fmt=json3, đổi sang track tiếng Anh (ưu tiên phụ đề người làm, sau đó tự động).
(() => {
  const seen = new Map(); // id video → link timedtext gần nhất có pot

  function note(u) {
    try {
      const x = new URL(u, location.href);
      if (x.pathname === "/api/timedtext" && x.searchParams.get("pot")) seen.set(x.searchParams.get("v"), x.href);
    } catch {
      /* không phải URL */
    }
  }
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    note(String(url));
    return open.call(this, method, url, ...rest);
  };
  const origFetch = window.fetch;
  window.fetch = function (input, ...rest) {
    note(typeof input === "string" ? input : input?.url || "");
    return origFetch.call(this, input, ...rest);
  };

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  async function captions(vid) {
    const p = document.getElementById("movie_player");
    const pr = p?.getPlayerResponse?.();
    if (!pr || pr.videoDetails?.videoId !== vid) throw new Error("player chưa tải xong video");
    const tracks = pr.captions?.playerCaptionsTracklistRenderer?.captionTracks || [];
    const en = tracks.filter((t) => t.languageCode === "en" || t.languageCode?.startsWith("en-"));
    const track = en.find((t) => t.kind !== "asr") || en.find((t) => t.kind === "asr");
    if (!track) throw new Error("Video không có phụ đề tiếng Anh");

    if (!seen.get(vid)) {
      // bật CC một thoáng để player tự gọi timedtext (kèm pot); phụ đề gốc đang bị ytdub ẩn nên không thấy
      const btn = document.querySelector("#movie_player .ytp-subtitles-button");
      const was = btn?.getAttribute("aria-pressed") === "true";
      if (btn && !was) btn.click();
      for (let i = 0; i < 80 && !seen.get(vid); i++) await sleep(100);
      if (btn && !was) btn.click();
    }
    const link = seen.get(vid);
    if (!link) throw new Error("không bắt được link phụ đề của player");
    const u = new URL(link);
    u.searchParams.set("lang", track.languageCode);
    if (track.kind === "asr") u.searchParams.set("kind", "asr");
    else u.searchParams.delete("kind");
    u.searchParams.delete("tlang"); // bỏ "dịch tự động" của YouTube nếu người xem đang bật
    u.searchParams.set("fmt", "json3");
    const r = await origFetch(u.href, { credentials: "include" });
    const text = r.ok ? await r.text() : "";
    if (!text) throw new Error(`YouTube trả phụ đề rỗng (HTTP ${r.status})`);
    return {
      title: pr.videoDetails.title || "",
      duration: Number(pr.videoDetails.lengthSeconds) || 0,
      kind: track.kind === "asr" ? "auto" : "manual",
      lang: track.languageCode,
      json3: JSON.parse(text),
    };
  }

  window.addEventListener("message", async (e) => {
    if (e.source !== window || e.data?.type !== "ytdub-get-captions") return;
    const reply = (d) => window.postMessage({ type: "ytdub-captions", id: e.data.id, ...d }, location.origin);
    try {
      reply({ data: await captions(e.data.vid) });
    } catch (err) {
      reply({ error: String(err?.message || err) });
    }
  });
})();
