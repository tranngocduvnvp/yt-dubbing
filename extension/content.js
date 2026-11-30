// ytdub — phát giọng thuyết minh + phụ đề song ngữ đồng bộ với video đang xem trên youtube.com.
// Server `ytdub serve` dịch + sinh giọng đi trước chỗ đang xem; script này chỉ hỏi trạng thái, tải audio từng câu
// và phát đúng mốc `at` của câu theo video.currentTime (tua / dừng / đổi tốc độ đều theo video).
(() => {
  const POLL_MS = 1500;
  const TICK_MS = 100;
  const PREFETCH_S = 45; // tải trước audio các câu trong 45 s tới
  const MAX_FETCH = 3;
  const LATE_OK = 1.0; // trễ ≤ 1 s so với mốc câu → vẫn phát (bắt đầu giữa chừng cho khớp), trễ hơn → bỏ câu
  const MAX_HOLD_MS = 45000; // dừng video chờ warmup tối đa 45 s

  let cfg = { enabled: true, subs: true, duck: 0.25, voice: 1.0 };
  let vid = null;
  let data = null; // JSON /api/state gần nhất
  let segs = []; // câu đã xử lý, theo `at` tăng dần
  const audioUrl = new Map(); // id câu → blob URL
  const fetching = new Set();
  const played = new Set();
  let cur = null; // { seg, el } câu đang phát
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

  const $ = (sel) => document.querySelector(sel);
  const player = () => document.getElementById("movie_player");
  const video = () => $("#movie_player video.html5-main-video") || $("video.html5-main-video");
  const videoId = () => (location.pathname === "/watch" ? new URLSearchParams(location.search).get("v") : null);

  function api(path, binary = false) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ type: "api", path, binary }, (r) =>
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
    p.classList.toggle("ytdub-on", cfg.enabled && cfg.subs);
    if (!seg || !cfg.subs) {
      u.root.style.display = "none";
      return;
    }
    const h = p.clientHeight || 360;
    u.root.style.setProperty("--ytdub-vi", `${Math.max(14, h * 0.047).toFixed(1)}px`);
    u.root.style.setProperty("--ytdub-en", `${Math.max(12, h * 0.038).toFixed(1)}px`);
    if (u.vi.textContent !== seg.vi) u.vi.textContent = seg.vi;
    if (u.en.textContent !== seg.en) u.en.textContent = seg.en;
    u.root.style.display = "block";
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
  function stopCur() {
    if (cur) {
      cur.el.pause();
      cur.el.src = "";
    }
    cur = null;
  }

  function play(seg, offset) {
    const v = video();
    const el = new Audio(audioUrl.get(seg.id));
    el.volume = cfg.voice;
    el.playbackRate = v.playbackRate;
    if (offset > 0.15) el.currentTime = offset;
    played.add(seg.id);
    cur = { seg, el };
    el.onended = () => {
      if (cur && cur.el === el) cur = null;
    };
    el.play().catch((e) => {
      if (cur && cur.el === el) cur = null;
      if (e.name === "NotAllowedError") {
        needGesture = true; // Chrome chặn tự phát tiếng khi trang chưa được bấm lần nào
        played.delete(seg.id);
      }
    });
  }

  function onSeek(t) {
    stopCur();
    played.clear();
    for (const s of segs) if (s.at < t - LATE_OK) played.add(s.id);
    poll();
  }

  function reset(newVid) {
    stopCur();
    restoreVolume();
    releaseHold();
    for (const u of audioUrl.values()) URL.revokeObjectURL(u);
    audioUrl.clear();
    fetching.clear();
    played.clear();
    segs = [];
    data = null;
    lastT = null;
    serverMsg = "";
    vid = newVid;
    setSub(null);
    setBadge("");
    if (vid && cfg.enabled) poll();
  }

  // ---------- chờ warmup: dừng video khi câu sắp tới chưa có giọng ----------
  function waitingFor(t) {
    if (!data || data.status === "loading") return "Đang đọc phụ đề video…";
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
    if (polling || !vid || !cfg.enabled) return;
    const v = video();
    if (!v) return;
    polling = true;
    const v0 = vid;
    const r = await api(`/api/state?v=${v0}&t=${v.currentTime.toFixed(1)}`);
    polling = false;
    if (v0 !== vid) return;
    if (!r.ok) {
      serverMsg =
        r.status === 0
          ? "ytdub: chưa kết nối được server — mở terminal chạy `ytdub serve`"
          : `ytdub: lỗi server ${r.status}`;
      releaseHold();
      return;
    }
    serverMsg = "";
    data = r.json;
    segs = data.segments.slice().sort((a, b) => a.at - b.at);
  }

  function tick() {
    const v = video();
    const id = videoId();
    if (id !== vid) reset(id);
    if (!v || !vid || !cfg.enabled) return;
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
      if (cur.el.playbackRate !== v.playbackRate) cur.el.playbackRate = v.playbackRate;
    }
    if (!cur && !v.paused && !needGesture) {
      for (const s of segs) {
        if (s.at > t + 0.05) break;
        if (played.has(s.id)) continue;
        if (t - s.at > LATE_OK || !s.audio) {
          played.add(s.id); // trễ quá (vd vừa tua tới giữa câu) hoặc câu không có giọng → bỏ
          continue;
        }
        if (!audioUrl.has(s.id)) break; // chưa tải xong → chờ (warmup dừng video nếu cần)
        play(s, t - s.at);
        break;
      }
    }
    duck(!!cur && !cur.el.paused);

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
    lastGesture = performance.now();
  };
  document.addEventListener("pointerdown", unlock, true);
  document.addEventListener("keydown", unlock, true);
  window.addEventListener("pagehide", restoreVolume);

  chrome.storage.sync.get(cfg, (got) => {
    cfg = { ...cfg, ...got };
    setInterval(tick, TICK_MS);
    setInterval(poll, POLL_MS);
  });
  chrome.storage.onChanged.addListener((changes) => {
    for (const [k, { newValue }] of Object.entries(changes)) cfg[k] = newValue;
    if (!cfg.enabled) {
      const keep = vid;
      reset(null);
      vid = keep; // giữ id để bật lại không bị tính là đổi video
      player()?.classList.remove("ytdub-on");
    } else {
      poll();
    }
  });
})();
