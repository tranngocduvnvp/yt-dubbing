// ytdub — phát giọng thuyết minh + phụ đề song ngữ đồng bộ với video đang xem trên youtube.com.
// Server `ytdub serve` dịch + sinh giọng đi trước chỗ đang xem; script này chỉ hỏi trạng thái, tải audio từng câu
// và phát đúng mốc `at` của câu theo video.currentTime (tua / dừng / đổi tốc độ đều theo video).
// Mặc định TẮT: chỉ video nào người dùng bấm nút "TM" (trên thanh điều khiển player hoặc popup) mới thuyết minh;
// danh sách video đã bật nhớ ở chrome.storage.local → mở lại video đó tự chạy tiếp (đã lưu sẵn ở server).
(() => {
  const POLL_MS = 1500;
  const TICK_MS = 100;
  const PREFETCH_S = 45; // tải trước audio các câu trong 45 s tới
  const MAX_FETCH = 3;
  const LATE_OK = 1.0; // trễ ≤ 1 s so với mốc câu → vẫn phát (bắt đầu giữa chừng cho khớp), trễ hơn → bỏ câu
  const MAX_HOLD_MS = 45000; // dừng video chờ warmup tối đa 45 s
  const MAX_DRIFT = 3.0; // giọng chậm hơn video (tốc độ < 1×) → câu sau chờ câu trước nói xong, trễ tối đa 3 s
  const MAX_VIDS = 500;

  // subMode: both | vi | en | off · rate: tốc độ giọng thuyết minh so với tốc độ video
  let cfg = { subMode: "both", duck: 0.25, voice: 1.0, rate: 1.0 };
  let vid = null;
  let on = false; // video đang xem đã được bật thuyết minh chưa
  let data = null; // JSON /api/state gần nhất
  let segs = []; // câu đã xử lý, theo `at` tăng dần
  const audioUrl = new Map(); // id câu → blob URL
  const fetching = new Set();
  const played = new Set();
  let cur = null; // { seg, el } câu đang phát
  let lastEnd = null; // { at, t }: mốc câu vừa nói xong + giờ video lúc nói xong (để câu sau nối tiếp khi giọng chậm)
  let lastT = null;
  let lastWall = 0;
  let hold = null; // { since } — script đang dừng video để chờ warmup
  let noHoldUntil = 0; // người dùng tự bấm play khi đang chờ → không dừng lại nữa một lúc
  let baseVol = null; // âm lượng người dùng trước khi vặn nhỏ tiếng gốc
  let lastSetVol = null;
  let needGesture = false;
  let lastGesture = -1e9;
  let serverMsg = "";
  let polling = false;
  let capsSent = null; // id video đã gửi phụ đề cho server

  // ---------- phụ đề tiếng Anh lấy trong Chrome (page.js) → server ----------
  function pageCaptions(id) {
    return new Promise((resolve) => {
      const rid = Math.random().toString(36).slice(2);
      const done = (e) => {
        if (e.source !== window || e.data?.type !== "ytdub-captions" || e.data.id !== rid) return;
        window.removeEventListener("message", done);
        clearTimeout(timer);
        resolve(e.data.error ? { error: e.data.error } : e.data.data);
      };
      const timer = setTimeout(() => {
        window.removeEventListener("message", done);
        resolve({ error: "hết giờ chờ phụ đề trong trang" });
      }, 15000);
      window.addEventListener("message", done);
      window.postMessage({ type: "ytdub-get-captions", id: rid, vid: id }, location.origin);
    });
  }

  async function sendCaptions(id) {
    if (capsSent === id) return;
    capsSent = id;
    const caps = await pageCaptions(id);
    if (id !== vid) return;
    await api(`/api/captions?v=${id}`, false, caps); // lỗi cũng gửi → server chuyển sang yt-dlp ngay
  }

  const $ = (sel) => document.querySelector(sel);
  const player = () => document.getElementById("movie_player");
  const video = () => $("#movie_player video.html5-main-video") || $("video.html5-main-video");
  const videoId = () => (location.pathname === "/watch" ? new URLSearchParams(location.search).get("v") : null);

  function api(path, binary = false, body = undefined) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ type: "api", path, binary, body }, (r) =>
          resolve(r || { ok: false, error: chrome.runtime.lastError?.message || "no reply" }),
        );
      } catch (e) {
        resolve({ ok: false, error: String(e) }); // extension vừa được tải lại → F5 trang
      }
    });
  }

  // ---------- giao diện: phụ đề + nhãn trạng thái ----------
  let ui = null;
  function ensureUi() {
    const p = player();
    if (!p) return null;
    if (ui && ui.root.isConnected && ui.root.parentElement === p) return ui;
    const root = document.createElement("div");
    root.id = "ytdub-sub";
    root.innerHTML = '<div class="ytdub-vi"></div><div class="ytdub-en"></div>';
    const badge = document.createElement("div");
    badge.id = "ytdub-badge";
    p.append(root, badge);
    ui = { root, badge, vi: root.querySelector(".ytdub-vi"), en: root.querySelector(".ytdub-en") };
    return ui;
  }

  function setSub(seg) {
    const u = ensureUi();
    if (!u) return;
    const p = player();
    const mode = cfg.subMode;
    p.classList.toggle("ytdub-on", on && mode !== "off"); // ẩn phụ đề gốc của YouTube khi hiện phụ đề của mình
    // khung phụ đề LUÔN có mặt khi bật TM, chỉ đổi chữ: bật / tắt display đè lên video ở đầu / cuối mỗi câu có thể làm
    // Chrome chuyển cách vẽ video (overlay ↔ composite) → khung hình khựng một nhịp
    const show = on && mode !== "off";
    const want = show ? "block" : "none";
    if (u.root.style.display !== want) u.root.style.display = want;
    if (!show) return;
    const h = p.clientHeight || 360;
    const fv = `${Math.max(14, h * 0.047).toFixed(1)}px`;
    if (u.root.style.getPropertyValue("--ytdub-vi") !== fv) {
      u.root.style.setProperty("--ytdub-vi", fv);
      u.root.style.setProperty("--ytdub-en", `${Math.max(12, h * 0.038).toFixed(1)}px`);
    }
    if (u.root.dataset.mode !== mode) u.root.dataset.mode = mode;
    const vi = !seg || mode === "en" ? "" : seg.vi;
    const en = !seg || mode === "vi" ? "" : seg.en;
    if (u.vi.textContent !== vi) u.vi.textContent = vi;
    if (u.en.textContent !== en) u.en.textContent = en;
  }

  // ---------- nút "TM" trên thanh điều khiển của player ----------
  function ensureButton() {
    let b = document.getElementById("ytdub-btn");
    const bar = $("#movie_player .ytp-right-controls");
    if (!bar) return;
    if (!b) {
      b = document.createElement("button");
      b.id = "ytdub-btn";
      b.className = "ytp-button";
      b.textContent = "TM";
      b.addEventListener("click", (e) => {
        e.stopPropagation();
        setOn(!on);
      });
    }
    if (b.parentElement !== bar) bar.prepend(b);
    b.classList.toggle("ytdub-active", on);
    const label = on ? "Tắt thuyết minh tiếng Việt" : "Bật thuyết minh tiếng Việt cho video này";
    if (b.title !== label) {
      b.title = label;
      b.setAttribute("aria-label", label);
      b.setAttribute("aria-pressed", String(on));
    }
  }

  function setBadge(text) {
    const u = ensureUi();
    if (!u) return;
    u.badge.textContent = text;
    u.badge.style.display = text ? "block" : "none";
  }

  // ---------- âm lượng tiếng gốc ----------
  function duck(on) {
    const v = video();
    if (!v) return;
    if (baseVol !== null && lastSetVol !== null && Math.abs(v.volume - lastSetVol) > 0.03) {
      baseVol = on ? Math.min(1, v.volume / Math.max(cfg.duck, 0.05)) : v.volume; // người dùng vừa chỉnh âm lượng
    }
    if (on && baseVol === null) baseVol = v.volume;
    if (baseVol === null) return;
    const want = on ? baseVol * cfg.duck : baseVol;
    let next = v.volume + (want - v.volume) * 0.35;
    if (Math.abs(want - next) < 0.01) next = want;
    v.volume = Math.max(0, Math.min(1, next));
    lastSetVol = v.volume;
    if (!on && next === want) {
      baseVol = null;
      lastSetVol = null;
    }
  }

  function restoreVolume() {
    const v = video();
    if (v && baseVol !== null) v.volume = baseVol;
    baseVol = null;
    lastSetVol = null;
  }

  // ---------- phát câu ----------
  // MỘT luồng âm thanh mở suốt phiên xem: AudioContext cố định + một thẻ <audio> dùng lại cho mọi câu. Trước đây
  // mỗi câu một new Audio() (24 kHz) → Chrome / PipeWire mở rồi đóng một luồng ra loa riêng ở đầu và cuối mỗi câu →
  // đồng hồ âm thanh mà YouTube dùng để đồng bộ hình bị khựng → khung hình đứng một nhịp đúng lúc bắt đầu / hết câu.
  let actx = null;
  let dubEl = null;
  let audioWait = 0; // lúc bắt đầu chờ AudioContext chạy
  function audioOut() {
    if (!actx) {
      actx = new AudioContext({ latencyHint: "playback" });
      dubEl = new Audio();
      dubEl.preservesPitch = true; // đổi tốc độ giọng không đổi cao độ
      actx.createMediaElementSource(dubEl).connect(actx.destination);
    }
    if (actx.state === "suspended") actx.resume().catch(() => {});
    return dubEl;
  }
  function closeAudio() {
    if (actx) actx.close().catch(() => {});
    actx = null;
    dubEl = null;
  }

  function stopCur() {
    if (cur) cur.el.pause();
    cur = null;
  }

  function play(seg, offset) {
    const v = video();
    const el = audioOut();
    if (actx.state !== "running") {
      // vừa tạo / vừa resume → chờ một chút; quá 1.5 s vẫn chưa chạy = Chrome chặn tiếng vì trang chưa được bấm
      const now = performance.now();
      if (!audioWait) audioWait = now;
      else if (now - audioWait > 1500) needGesture = true;
      return;
    }
    audioWait = 0;
    el.src = audioUrl.get(seg.id);
    el.volume = cfg.voice;
    el.playbackRate = v.playbackRate * cfg.rate;
    if (offset > 0.15) el.currentTime = offset;
    played.add(seg.id);
    cur = { seg, el };
    el.onended = () => {
      if (cur && cur.seg === seg) cur = null;
      lastEnd = { at: seg.at, t: video()?.currentTime ?? 0 };
    };
    el.play().catch((e) => {
      if (cur && cur.seg === seg) cur = null;
      if (e.name === "NotAllowedError") {
        needGesture = true;
        played.delete(seg.id);
      }
    });
  }

  function onSeek(t) {
    stopCur();
    lastEnd = null;
    played.clear();
    for (const s of segs) if (s.at < t - LATE_OK) played.add(s.id);
    poll();
  }

  function clear() {
    stopCur();
    closeAudio(); // tắt TM / đổi video → nhả luồng âm thanh
    restoreVolume();
    releaseHold();
    for (const u of audioUrl.values()) URL.revokeObjectURL(u);
    audioUrl.clear();
    fetching.clear();
    played.clear();
    segs = [];
    data = null;
    lastT = null;
    lastEnd = null;
    serverMsg = "";
    capsSent = null;
    setSub(null);
    setBadge("");
  }

  function reset(newVid) {
    clear();
    vid = newVid;
    on = false;
    if (!vid) return;
    chrome.storage.local.get({ dubVids: {} }, ({ dubVids }) => {
      if (vid !== newVid) return;
      on = !!dubVids[vid]; // video đã bật thuyết minh lần trước → tự chạy tiếp
      if (on) poll();
    });
  }

  function setOn(flag) {
    if (!vid || flag === on) return;
    on = flag;
    if (on) audioOut(); // mở luồng âm thanh ngay lúc bấm TM (cú bấm là thao tác người dùng → Chrome cho phát tiếng)
    if (!on) {
      clear();
      player()?.classList.remove("ytdub-on");
    } else {
      poll();
    }
    const id = vid;
    chrome.storage.local.get({ dubVids: {} }, ({ dubVids }) => {
      if (flag) dubVids[id] = Date.now();
      else delete dubVids[id];
      const keys = Object.keys(dubVids);
      if (keys.length > MAX_VIDS) {
        keys.sort((a, b) => dubVids[a] - dubVids[b]);
        for (const k of keys.slice(0, keys.length - MAX_VIDS)) delete dubVids[k];
      }
      chrome.storage.local.set({ dubVids });
    });
  }

  // ---------- chờ warmup: dừng video khi câu sắp tới chưa có giọng ----------
  function waitingFor(t) {
    if (!data || data.status === "loading" || data.status === "need_captions") return "Đang đọc phụ đề video…";
    if (data.status === "error") return "";
    const w = data.windows.find((w) => w.start <= t + 0.3 && t + 0.3 < w.end);
    if (w && (w.state === "pending" || w.state === "running")) return "Đang dịch + tạo giọng…";
    const due = segs.find((s) => !played.has(s.id) && s.at <= t + 0.15 && t - s.at <= LATE_OK);
    if (due && due.audio && !audioUrl.has(due.id)) return "Đang tải giọng…";
    return "";
  }

  function releaseHold() {
    if (!hold) return;
    hold = null;
    const v = video();
    if (v && v.paused) v.play().catch(() => {});
  }

  function prefetch(t) {
    for (const s of segs) {
      if (fetching.size >= MAX_FETCH) break;
      if (!s.audio || audioUrl.has(s.id) || fetching.has(s.id)) continue;
      if (s.at + s.dur < t - 1 || s.at > t + PREFETCH_S) continue;
      fetching.add(s.id);
      const v0 = vid;
      api(`/api/audio?v=${v0}&id=${s.id}`, true).then((r) => {
        fetching.delete(s.id);
        if (!r.ok || v0 !== vid) return;
        const bin = Uint8Array.from(atob(r.b64), (c) => c.charCodeAt(0));
        audioUrl.set(s.id, URL.createObjectURL(new Blob([bin], { type: "audio/wav" })));
      });
    }
  }

  async function poll() {
    if (polling || !vid || !on) return;
    const v = video();
    if (!v) return;
    polling = true;
    const v0 = vid;
    const r = await api(`/api/state?v=${v0}&t=${v.currentTime.toFixed(1)}`);
    polling = false;
    if (v0 !== vid || !on) return;
    if (!r.ok) {
      serverMsg =
        r.status === 0
          ? "ytdub: chưa kết nối được server — chạy `ytdub serve` hoặc kiểm tra địa chỉ server trong popup"
          : r.status === 401
            ? "ytdub: sai token — mở popup, dán đúng YTDUB_TOKEN của server"
            : r.status
              ? `ytdub: lỗi server ${r.status}`
              : `ytdub: ${r.error || "không gọi được extension"}`;
      releaseHold();
      return;
    }
    serverMsg = "";
    data = r.json;
    segs = data.segments.slice().sort((a, b) => a.at - b.at);
    if (data.status === "need_captions") sendCaptions(v0);
  }

  // extension vừa được cập nhật / tải lại (chrome://extensions ↻) → script cũ trong tab này mất kết nối với extension,
  // mọi lời gọi hỏng. Dừng hẳn, trả âm lượng, gỡ giao diện, nhắc F5 (script mới chỉ chạy khi tải lại trang).
  const timers = [];
  function retire() {
    for (const t of timers) clearInterval(t);
    const wasOn = on;
    stopCur();
    closeAudio();
    restoreVolume();
    releaseHold();
    on = false;
    player()?.classList.remove("ytdub-on");
    document.getElementById("ytdub-btn")?.remove();
    ui?.root.remove();
    if (wasOn && ui) {
      ui.badge.textContent = "ytdub vừa được cập nhật — bấm F5 để bật lại thuyết minh";
      ui.badge.style.display = "block";
      setTimeout(() => ui.badge.remove(), 10000);
    } else ui?.badge.remove();
  }

  function tick() {
    if (!chrome.runtime?.id) return retire();
    const v = video();
    const id = videoId();
    if (id !== vid) reset(id);
    if (vid) ensureButton();
    if (!v || !vid || !on) return;
    const p = player();
    if (p && p.classList.contains("ad-showing")) {
      // quảng cáo dùng chung thẻ video → tạm ngưng hết
      stopCur();
      duck(false);
      setSub(null);
      setBadge("");
      lastT = null;
      return;
    }

    const t = v.currentTime;
    const now = performance.now();
    if (lastT !== null) {
      const expect = lastT + (v.paused ? 0 : ((now - lastWall) / 1000) * v.playbackRate);
      if (Math.abs(t - expect) > 1.2) onSeek(t);
    }
    lastT = t;
    lastWall = now;

    prefetch(t);

    // warmup: dừng video tới khi câu sắp nói có giọng
    const wait = serverMsg ? "" : waitingFor(t);
    if (hold && !v.paused) {
      if (now - lastGesture < 1500) {
        hold = null; // người dùng tự bấm play → tôn trọng, không dừng lại nữa trong 20 s
        noHoldUntil = now + 20000;
      } else {
        v.pause(); // YouTube tự phát lại (hết buffer, autoplay…) → vẫn đang chờ warmup
      }
    }
    if (wait && !hold && !v.paused && now > noHoldUntil && data?.status !== "error") {
      hold = { since: now };
      v.pause();
    } else if (hold && (!wait || now - hold.since > MAX_HOLD_MS)) {
      releaseHold();
    }

    // câu đang phát theo video
    if (cur) {
      if (v.paused && !cur.el.paused) cur.el.pause();
      if (!v.paused && cur.el.paused && !cur.el.ended && !needGesture) cur.el.play().catch(() => {});
      if (cur.el.playbackRate !== v.playbackRate * cfg.rate) cur.el.playbackRate = v.playbackRate * cfg.rate;
    }
    if (!cur && !v.paused && !needGesture) {
      for (const s of segs) {
        if (s.at > t + 0.05) break;
        if (played.has(s.id)) continue;
        // tới mốc lúc câu trước còn đang nói (giọng chậm hơn) → nói nối tiếp từ đầu câu, không bỏ
        const queued = lastEnd && s.at > lastEnd.at && s.at <= lastEnd.t + 0.05;
        if (t - s.at > (queued ? MAX_DRIFT : LATE_OK) || !s.audio) {
          played.add(s.id); // trễ quá (vd vừa tua tới giữa câu) hoặc câu không có giọng → bỏ
          continue;
        }
        if (!audioUrl.has(s.id)) break; // chưa tải xong → chờ (warmup dừng video nếu cần)
        play(s, queued ? 0 : t - s.at);
        break;
      }
    }
    // bật thuyết minh → tiếng gốc luôn ở mức thanh "Tiếng gốc khi bật thuyết minh", kể cả giữa các câu (vặn to lại
    // sau mỗi câu nghe giật); tắt TM / quảng cáo → trả âm lượng cũ
    duck(true);

    const show = segs.find((s) => s.show[0] <= t && t < s.show[1]);
    setSub(show);
    setBadge(
      serverMsg ||
        (needGesture ? "🔇 Bấm vào trang một lần để bật tiếng thuyết minh" : "") ||
        (data?.status === "error" ? `ytdub: ${data.error}` : "") ||
        (hold ? `⏳ ${wait}` : "") ||
        (data?.note ? `ytdub: ${data.note}` : ""),
    );
  }

  // ---------- khởi động ----------
  const unlock = () => {
    needGesture = false;
    audioWait = 0;
    if (actx && actx.state === "suspended") actx.resume().catch(() => {});
    lastGesture = performance.now();
  };
  document.addEventListener("pointerdown", unlock, true);
  document.addEventListener("keydown", unlock, true);
  window.addEventListener("pagehide", restoreVolume);

  chrome.storage.sync.get(cfg, (got) => {
    cfg = { ...cfg, ...got };
    timers.push(setInterval(tick, TICK_MS), setInterval(poll, POLL_MS));
  });
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "sync") {
      for (const [k, { newValue }] of Object.entries(changes)) if (k in cfg) cfg[k] = newValue;
      if (cur && "voice" in changes) cur.el.volume = cfg.voice;
    } else if (area === "local" && changes.dubVids && vid) {
      setOn(!!(changes.dubVids.newValue || {})[vid]); // bật / tắt cùng video ở tab khác
    }
  });
  // popup hỏi / bật / tắt video đang xem ở tab này
  chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
    if (msg.type === "get") reply({ vid, on });
    else if (msg.type === "set") {
      setOn(msg.on);
      reply({ vid, on });
    }
  });
})();
