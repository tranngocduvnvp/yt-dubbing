"use strict";
// Giao diện ứng dụng ytdub — gọi /api/admin/* của server cục bộ (khoá admin truyền qua #k=… khi mở cửa sổ).

const KEY = (() => {
  const m = location.hash.match(/k=([\w-]+)/);
  if (m) {
    sessionStorage.setItem("ytdub-k", m[1]);
    history.replaceState(null, "", location.pathname);
    return m[1];
  }
  return sessionStorage.getItem("ytdub-k") || "";
})();

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

async function api(path, { method = "GET", body } = {}) {
  const r = await fetch(path, {
    method,
    headers: { "X-Ytdub-Admin": KEY, ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) {
    const t = await r.text().catch(() => "");
    const e = new Error(t || `HTTP ${r.status}`);
    e.status = r.status;
    throw e;
  }
  return r.json();
}

// ---------- định dạng ----------
const fmtDur = (s) => {
  s = Math.max(0, Math.round(s || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(x).padStart(2, "0")}` : `${m}:${String(x).padStart(2, "0")}`;
};
const fmtAgo = (ts) => {
  const d = Date.now() / 1000 - ts;
  if (d < 60) return "vừa xong";
  if (d < 3600) return `${Math.floor(d / 60)} phút trước`;
  if (d < 86400) return `${Math.floor(d / 3600)} giờ trước`;
  if (d < 86400 * 30) return `${Math.floor(d / 86400)} ngày trước`;
  return new Date(ts * 1000).toLocaleDateString("vi-VN");
};
const fmtBytes = (n) => {
  if (n == null) return "";
  const u = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n >= 100 || i === 0 ? 0 : 1)} ${u[i]}`;
};
const fmtNum = (n) => (n ?? 0).toLocaleString("vi-VN");
let USD_VND = 26000;
const fmtVnd = (usd) => {
  const v = usd * USD_VND;
  return v < 1000 ? `${Math.round(v)} ₫` : `${fmtNum(Math.round(v))} ₫`;
};
const fmtUsd = (usd) => (usd < 0.01 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(2)}`);
const THUMBS = {}; // id → ảnh bìa (TikTok / Douyin… không có ảnh ở i.ytimg.com)
const thumb = (id) => THUMBS[id] || `https://i.ytimg.com/vi/${encodeURIComponent(id)}/mqdefault.jpg`;
const thumbHd = (id) => THUMBS[id] || `https://i.ytimg.com/vi/${encodeURIComponent(id)}/hqdefault.jpg`;
const LANGS = { auto: "Tự nhận", en: "Tiếng Anh", zh: "Tiếng Trung", ja: "Tiếng Nhật", ko: "Tiếng Hàn" };
const LANG_SHORT = { en: "Anh", zh: "Trung", ja: "Nhật", ko: "Hàn", yue: "Quảng Đông" };
const PLATFORM = (p) => ({ TikTok: "TikTok", Douyin: "Douyin", BiliBili: "Bilibili", Kuaishou: "Kuaishou", Local: "File trên máy" })[p] || p;

// ---------- thông báo ----------
function toast(msg, kind = "ok", ms = 3200) {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.innerHTML = `<i data-icon="${kind === "ok" ? "check" : kind === "bad" ? "alert" : "info"}"></i><span>${esc(msg)}</span>`;
  $("#toasts").append(el);
  paintIcons(el);
  setTimeout(() => el.remove(), ms);
}

function confirmBox(title, body, yes = "Xoá") {
  return new Promise((res) => {
    $("#m-title").textContent = title;
    $("#m-body").textContent = body;
    $("#m-yes").textContent = yes;
    $("#modal").classList.remove("hidden");
    const done = (v) => {
      $("#modal").classList.add("hidden");
      $("#m-yes").onclick = $("#m-no").onclick = null;
      res(v);
    };
    $("#m-yes").onclick = () => done(true);
    $("#m-no").onclick = () => done(false);
  });
}

async function copyText(t) {
  // Chép kiểu cũ trước: trong cửa sổ app (Qt WebEngine), navigator.clipboard xin quyền và pywebview xử lý lỗi
  // yêu cầu đó → lời gọi treo mãi, không chép được.
  const ta = Object.assign(document.createElement("textarea"), { value: t });
  ta.style.cssText = "position:fixed;opacity:0";
  document.body.append(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {}
  ta.remove();
  if (!ok) {
    try {
      await Promise.race([navigator.clipboard.writeText(t), new Promise((_, no) => setTimeout(no, 1500))]);
      ok = true;
    } catch {}
  }
  toast(ok ? "Đã chép" : "Không chép được — bôi đen link rồi bấm Ctrl+C", ok ? "ok" : "bad");
}

async function saveFile(filename, content) {
  const py = window.pywebview?.api;
  if (py?.save_file) {
    const p = await py.save_file(filename, content);
    if (p) toast(`Đã lưu ${p}`, "ok", 4500);
    return;
  }
  const a = Object.assign(document.createElement("a"), {
    href: URL.createObjectURL(new Blob([content], { type: "text/plain;charset=utf-8" })),
    download: filename,
  });
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

const openThing = (what, extra = {}) =>
  api("/api/admin/open", { method: "POST", body: { what, ...extra } })
    .then((r) => !r.ok && toast(r.error || "Không mở được", "bad"))
    .catch((e) => toast(e.message, "bad"));

// ---------- điều hướng ----------
let page = "home";
function go(p) {
  page = p;
  $$(".nav button").forEach((b) => b.classList.toggle("active", b.dataset.page === p));
  $$(".page").forEach((s) => s.classList.toggle("active", s.id === `page-${p}`));
  $(".main").scrollTop = 0;
  if (p === "library") loadLibrary();
  if (p === "home") refreshHome();
  if (p === "logs") pollLogs();
  if (p === "servers") pollServers();
}
document.addEventListener("click", (e) => {
  const g = e.target.closest("[data-goto]");
  if (g) go(g.dataset.goto);
  const nav = e.target.closest(".nav button");
  if (nav) go(nav.dataset.page);
  const cp = e.target.closest("[data-copy]");
  if (cp) copyText(cp.dataset.copy);
  if (!e.target.closest(".menu")) $$(".menu-pop").forEach((m) => m.classList.remove("on"));
});

// ---------- giao diện sáng / tối ----------
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  localStorage.setItem("ytdub-theme", t);
  const i = $("#theme-btn i");
  i.dataset.icon = t === "dark" ? "sun" : "moon";
  paintIcons($("#theme-btn"));
}
$("#theme-btn").onclick = () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");

// ---------- dữ liệu chung ----------
let INFO = null;
let LIB = [];
let STATUS = null;

async function loadInfo() {
  INFO = await api("/api/admin/bootstrap");
  fillProviders(INFO.providers);
  USD_VND = INFO.config.usd_vnd || 26000;
  $("#ver").textContent = `v${INFO.version}`;
  $("#ext-path").textContent = INFO.extension_dir;
  $("#ext-server").textContent = `http://127.0.0.1:${INFO.config.port}`;
  $("#onboard").classList.toggle("hidden", INFO.config.llm_ready);
  $("#nav-warn").classList.toggle("hidden", INFO.config.llm_ready);
  $("#port-banner").classList.toggle("hidden", !INFO.port_conflict);
  $("#port-want").textContent = INFO.config.port;
  fillSettings(INFO.config);
}

function serverPill() {
  const pill = $("#server-pill");
  const s = STATUS;
  pill.className = "server-pill";
  if (!s) { $("#server-text").textContent = "Mất kết nối server"; pill.classList.add("bad"); return; }
  if (s.port_conflict) { pill.classList.add("warn"); $("#server-text").textContent = `Cổng ${INFO?.config.port} bận`; return; }
  if (!s.configured) { pill.classList.add("warn"); $("#server-text").textContent = "Chưa có API key"; return; }
  pill.classList.add("ok");
  $("#server-text").textContent = `Đang chạy · cổng ${s.port}`;
}

async function pollStatus() {
  try {
    STATUS = await api("/api/admin/status");
  } catch {
    STATUS = null;
  }
  serverPill();
  if (page === "home") renderHome();
}

// ---------- tổng quan ----------
function renderChecks() {
  const c = INFO.config;
  const s = STATUS;
  const ap = s?.apply || INFO.apply;
  const items = [];
  const pname = (PROVIDERS[c.provider]?.name || "LLM").split(" (")[0].split(" · ")[0];
  items.push(c.llm_ready
    ? { k: "ok", t: `${pname} · ${c.model}` }
    : { k: "bad", t: "Chưa cấu hình mô hình dịch", go: "settings" });
  if (ap.state === "measuring") items.push({ k: "wait", t: "Đang đo tốc độ giọng OmniVoice…" });
  else if (c.tts === "omnivoice") {
    items.push(c.omni_url
      ? { k: ap.message ? "warn" : "ok", t: `OmniVoice${s?.sps ? ` · ${s.sps} âm tiết/s` : ""}`, go: ap.message ? "settings" : null }
      : { k: "warn", t: "OmniVoice chưa có địa chỉ", go: "settings" });
  } else items.push({ k: "ok", t: `Edge-tts · ${c.voice.includes("NamMinh") ? "Nam Minh" : "Hoài My"}` });
  items.push(s?.port_conflict
    ? { k: "bad", t: `Cổng ${c.port} đang bận` }
    : { k: s ? "ok" : "bad", t: s ? `Server 127.0.0.1:${s.port}` : "Server không phản hồi" });
  items.push({ k: "warn", t: "Cài extension Chrome", go: "extension", soft: true });
  $("#checks").innerHTML = items.map((i) =>
    `<span class="check ${i.k}" ${i.go ? `data-goto="${i.go}"` : ""}><span class="ck">${i.k === "ok" ? "✓" : i.k === "wait" ? "↻" : "!"}</span>${esc(i.t)}</span>`
  ).filter((_, n) => !(items[n].soft && LIB.length)).join("");

  const ready = c.llm_ready && s && !s.port_conflict;
  $("#hero-kicker").textContent = ready ? "SẴN SÀNG" : "CẦN THIẾT LẬP";
  $("#hero-title").textContent = ready ? "Sẵn sàng thuyết minh" : !c.llm_ready ? "Còn một bước nữa" : "Có vấn đề cần xử lý";
  $("#hero-sub").textContent = ready
    ? "Mở video YouTube tiếng Anh trên Chrome và bấm nút TM. Giữ ứng dụng mở trong lúc xem."
    : ap.message || "Chọn nhà cung cấp, nhập API key và model trong Cài đặt để bắt đầu.";
  if (ready && ap.message) $("#hero-sub").textContent = ap.message;
}

function renderActive() {
  const vids = (STATUS?.videos || []).filter((v) => v.idle < 150);
  $("#active-hint").textContent = vids.length ? `${vids.length} video` : "Mở video trên YouTube và bấm nút TM";
  if (!vids.length) {
    $("#active-list").innerHTML = `<div class="placeholder">Chưa có video nào đang được thuyết minh.</div>`;
    return;
  }
  const st = { need_captions: "Đang lấy phụ đề…", loading: "Đang chia câu…", ready: "Đang dịch", error: "Lỗi" };
  $("#active-list").innerHTML = vids.map((v) => {
    const pct = v.windows ? Math.round((v.done / v.windows) * 100) : 0;
    const label = v.status === "ready" && v.done === v.windows && v.windows ? "Xong cả video" : st[v.status] || v.status;
    return `<div class="act">
      <img src="${thumb(v.id)}" alt="" onerror="this.style.visibility='hidden'">
      <div>
        <div class="act-title">${esc(v.title || v.id)}</div>
        <div class="act-sub"><span>${esc(label)}</span>${v.windows ? `<span>${v.done}/${v.windows} đoạn</span>` : ""}<span>đang xem ${fmtDur(v.playhead)}</span>${v.error ? `<span class="err">${esc(v.error)}</span>` : v.note ? `<span class="err">${esc(v.note)}</span>` : ""}</div>
        <div class="progress"><span style="width:${pct}%"></span></div>
      </div></div>`;
  }).join("");
}

async function renderUsage() {
  try {
    const u = await api("/api/usage?days=7");
    USD_VND = u.usd_vnd || USD_VND;
    const today = u.days[0]?.usd || 0;
    $("#st-today").textContent = fmtVnd(today);
    $("#st-total").textContent = fmtVnd(u.total.usd);
    $("#st-today").title = fmtUsd(today);
    $("#st-total").title = `${fmtUsd(u.total.usd)} · ${fmtNum(u.total.tokens_in + u.total.tokens_out)} token · từ ${u.since || "–"}`;
    $("#usage-model").textContent = `${u.model} · $${u.price_in}/$${u.price_out} mỗi 1M token`;
    const days = [...u.days].reverse();
    const max = Math.max(...days.map((d) => d.usd), 1e-9);
    $("#usage-bars").innerHTML = days.map((d) => {
      const h = d.usd ? Math.max(6, (d.usd / max) * 100) : 2;
      const dt = new Date(d.day + "T00:00:00");
      const lbl = dt.toLocaleDateString("vi-VN", { weekday: "short" });
      return `<div class="bar" title="${d.day}: ${fmtUsd(d.usd)} · ${fmtNum(d.tokens_in)} vào / ${fmtNum(d.tokens_out)} ra · ${d.calls} lượt · ${d.cache_hits} lần dùng cache">
        <span class="val">${d.usd ? fmtVnd(d.usd) : ""}</span><div class="col ${d.usd ? "" : "zero"}" style="height:${h}%"></div><span class="lbl">${esc(lbl)}</span></div>`;
    }).join("");
  } catch {
    $("#st-today").textContent = $("#st-total").textContent = "–";
    $("#usage-bars").innerHTML = `<div class="placeholder" style="grid-column:1/-1">Nhập API key để xem chi phí.</div>`;
  }
}

function renderHome() {
  if (!INFO) return;
  renderChecks();
  renderActive();
}

async function refreshHome() {
  renderHome();
  renderUsage();
  await loadLibrary(true);
  $("#st-videos").textContent = fmtNum(LIB.length);
  $("#st-sent").textContent = fmtNum(LIB.reduce((a, x) => a + x.sentences, 0));
  const r = LIB.slice(0, 4);
  $("#recent").innerHTML = r.length ? r.map(cardHtml).join("") : `<div class="placeholder" style="grid-column:1/-1">Video bạn đã thuyết minh sẽ hiện ở đây.</div>`;
  paintIcons($("#recent"));
  renderChecks();
}

// ---------- thư viện ----------
let libFilter = "all";
function cardHtml(x) {
  const pct = Math.round(x.progress * 100);
  return `<article class="vcard" data-vid="${esc(x.id)}">
    <div class="thumb">
      <img src="${thumb(x.id)}" alt="" loading="lazy" onerror="this.style.display='none'">
      <span class="src ${x.source}">${x.source === "live" ? "Xem trực tiếp" : "Video xuất file"}</span>
      ${x.duration ? `<span class="dur">${fmtDur(x.duration)}</span>` : ""}
      <div class="bar-prog"><span style="width:${pct}%"></span></div>
    </div>
    <div class="vbody">
      <div class="vtitle">${esc(x.title || x.id)}</div>
      ${x.preview ? `<div class="vprev">“${esc(x.preview)}”</div>` : ""}
      <div class="vmeta">
        <span><i data-icon="text"></i>${fmtNum(x.sentences)} câu · ${pct}%</span>
        <span><i data-icon="clock"></i>${fmtAgo(x.last_seen)}</span>
        ${x.size != null ? `<span><i data-icon="disk"></i>${fmtBytes(x.size)}</span>` : ""}
      </div>
    </div></article>`;
}

async function loadLibrary(silent = false) {
  try {
    const r = await api("/api/admin/library");
    LIB = r.items;
    for (const x of LIB) if (x.thumbnail && x.id.length !== 11) THUMBS[x.id] = x.thumbnail;
  } catch (e) {
    if (!silent) toast(`Không đọc được thư viện: ${e.message}`, "bad");
  }
  $("#nav-count").textContent = LIB.length || "";
  if (page === "library") renderLibrary();
}

function renderLibrary() {
  const q = $("#lib-q").value.trim().toLowerCase();
  let xs = LIB.filter((x) => libFilter === "all" || (libFilter === "live" ? x.has_live : x.has_offline || x.outputs.length));
  if (q) xs = xs.filter((x) => `${x.title} ${x.author} ${x.id}`.toLowerCase().includes(q));
  const sort = $("#lib-sort").value;
  const by = { recent: (a, b) => b.last_seen - a.last_seen, title: (a, b) => (a.title || a.id).localeCompare(b.title || b.id, "vi"),
    long: (a, b) => b.duration - a.duration, size: (a, b) => (b.size || 0) - (a.size || 0) }[sort];
  xs.sort(by);
  const total = LIB.reduce((a, x) => a + (x.size || 0), 0);
  $("#lib-sub").textContent = LIB.length
    ? `${LIB.length} video · ${fmtNum(LIB.reduce((a, x) => a + x.sentences, 0))} câu đã dịch · ${fmtBytes(total)} trên đĩa`
    : "Các video bạn đã xem có thuyết minh.";
  $("#lib-grid").innerHTML = xs.map(cardHtml).join("");
  $("#lib-empty").classList.toggle("hidden", LIB.length > 0);
  if (LIB.length && !xs.length) $("#lib-grid").innerHTML = `<div class="placeholder" style="grid-column:1/-1">Không có video nào khớp “${esc(q)}”.</div>`;
  paintIcons($("#lib-grid"));
}
$("#lib-q").oninput = renderLibrary;
$("#lib-sort").onchange = renderLibrary;
$("#lib-filter").onclick = (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  libFilter = b.dataset.f;
  $$("#lib-filter button").forEach((x) => x.classList.toggle("on", x === b));
  renderLibrary();
};
$("#lib-refresh").onclick = () => loadLibrary().then(() => toast("Đã làm mới", "info", 1500));
$("#lib-open-data").onclick = () => openThing("data");
document.addEventListener("click", (e) => {
  const c = e.target.closest(".vcard");
  if (c) openDrawer(c.dataset.vid);
});

// ---------- chi tiết video ----------
let CUR = null;
let mode = "bi";

async function openDrawer(vid) {
  $("#drawer").classList.add("on");
  $("#drawer-back").classList.add("on");
  $("#d-img").src = thumbHd(vid);
  $("#d-title").textContent = LIB.find((x) => x.id === vid)?.title || vid;
  $("#d-lines").innerHTML = `<div class="placeholder" style="margin:14px">Đang tải…</div>`;
  $("#d-q").value = "";
  try {
    CUR = await api(`/api/admin/library/${encodeURIComponent(vid)}`);
  } catch (e) {
    $("#d-lines").innerHTML = `<div class="placeholder" style="margin:14px">Không tải được: ${esc(e.message)}</div>`;
    return;
  }
  $("#d-title").textContent = CUR.title || vid;
  const pct = Math.round(CUR.progress * 100);
  $("#d-meta").innerHTML = [
    CUR.author && `<span><i data-icon="video"></i>${esc(CUR.author)}</span>`,
    CUR.duration && `<span><i data-icon="clock"></i>${fmtDur(CUR.duration)}</span>`,
    `<span><i data-icon="text"></i>${fmtNum(CUR.sentences)} câu · đã dịch ${pct}%</span>`,
    `<span><i data-icon="globe"></i>${CUR.source === "live" ? "Xem trực tiếp" : "Video xuất file"}${CUR.platform && CUR.id.length !== 11 ? ` · ${esc(PLATFORM(CUR.platform))}` : ""} · ${esc(LANG_SHORT[CUR.lang] || CUR.lang)} → Việt${CUR.caption_kind ? ` · ${CUR.caption_kind === "auto" ? "phụ đề tự động" : CUR.caption_kind === "whisper" ? "Whisper nghe" : "phụ đề " + esc(CUR.caption_kind)}` : ""}</span>`,
    `<span><i data-icon="disk"></i>${fmtBytes(CUR.size)}</span>`,
    `<span><i data-icon="refresh"></i>${fmtAgo(CUR.last_seen)}</span>`,
  ].filter(Boolean).join("");
  $("#d-mp4").classList.toggle("hidden", !CUR.outputs.length);
  $("#d-render").classList.toggle("hidden", !CUR.has_live);
  const yt = CUR.id.length === 11 && !CUR.url?.match(/tiktok|douyin|bilibili/);
  $("#d-yt").innerHTML = `<i data-icon="play"></i>${yt ? "Xem có thuyết minh" : CUR.platform === "Local" ? "Mở video gốc" : `Mở trang ${esc(PLATFORM(CUR.platform) || "gốc")}`}`;
  $("#d-mode button[data-m=en]").textContent = LANGS[CUR.lang] && CUR.lang !== "en" ? LANGS[CUR.lang] : "English";
  paintIcons($("#drawer"));
  renderLines();
}

function hl(text, q) {
  const t = esc(text);
  if (!q) return t;
  const re = new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
  return t.replace(re, (m) => `<mark>${m}</mark>`);
}

function renderLines() {
  if (!CUR) return;
  const q = $("#d-q").value.trim();
  const ql = q.toLowerCase();
  const segs = CUR.segments.filter((s) => !ql || s.vi.toLowerCase().includes(ql) || s.en.toLowerCase().includes(ql));
  if (!segs.length) {
    $("#d-lines").innerHTML = `<div class="placeholder" style="margin:14px">${CUR.segments.length ? "Không tìm thấy." : "Video này chưa có câu nào được dịch."}</div>`;
    return;
  }
  $("#d-lines").innerHTML = segs.map((s) => `<div class="ln">
      <button class="ts" data-t="${s.start}" title="Mở YouTube tại ${fmtDur(s.start)}">${fmtDur(s.start)}</button>
      <div>${mode !== "en" ? `<div class="vi">${hl(s.vi, q)}</div>` : ""}${mode !== "vi" ? `<div class="${mode === "en" ? "vi" : "en"}">${hl(s.en, q)}</div>` : ""}</div>
    </div>`).join("");
}

function closeDrawer() {
  $("#drawer").classList.remove("on");
  $("#drawer-back").classList.remove("on");
}
$("#d-close").onclick = closeDrawer;
$("#drawer-back").onclick = closeDrawer;
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });
$("#d-q").oninput = renderLines;
$("#d-mode").onclick = (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  mode = b.dataset.m;
  $$("#d-mode button").forEach((x) => x.classList.toggle("on", x === b));
  renderLines();
};
$("#d-lines").onclick = (e) => {
  const t = e.target.closest(".ts");
  if (t && CUR) openThing("youtube", { vid: CUR.id, t: t.dataset.t });
};
$("#d-yt").onclick = $("#d-play").onclick = () => CUR && openThing("youtube", { vid: CUR.id });
$("#d-folder").onclick = () => CUR && openThing("video", { vid: CUR.id });
$("#d-mp4").onclick = () => CUR && openThing("output", { vid: CUR.id });
$("#d-copy").onclick = () => CUR && copyText(CUR.segments.map((s) => s.vi).filter(Boolean).join("\n"));
$("#d-export").onclick = () => $("#d-export-menu").classList.toggle("on");
$("#d-export-menu").onclick = async (e) => {
  const b = e.target.closest("button");
  if (!b || !CUR) return;
  $("#d-export-menu").classList.remove("on");
  try {
    const r = await api(`/api/admin/library/${encodeURIComponent(CUR.id)}/export?fmt=${b.dataset.fmt}`);
    await saveFile(r.filename, r.content);
  } catch (err) {
    toast(`Xuất lỗi: ${err.message}`, "bad");
  }
};
$("#d-del").onclick = async () => {
  if (!CUR) return;
  const ok = await confirmBox("Xoá dữ liệu video này?",
    `Xoá bản dịch, giọng đã sinh và file tải về của “${CUR.title || CUR.id}” (${fmtBytes(CUR.size)}). Xem lại sẽ phải dịch lại và tốn phí.`);
  if (!ok) return;
  try {
    const r = await api(`/api/admin/library/${encodeURIComponent(CUR.id)}`, { method: "DELETE" });
    toast(`Đã xoá · giải phóng ${fmtBytes(r.freed)}`);
    closeDrawer();
    LIB = LIB.filter((x) => x.id !== CUR.id);
    CUR = null;
    renderLibrary();
    $("#nav-count").textContent = LIB.length || "";
  } catch (e) {
    toast(`Không xoá được: ${e.message}`, "bad");
  }
};

// ---------- cài đặt ----------
const form = $("#settings");
let saved = null;

let PROVIDERS = {}; // id → {name, base_url, model, key_url, no_key}
let savedProvider = null; // nhà cung cấp của key đã lưu
const PROV_URL = () => form.elements.base_url.value.trim();

function fillProviders(list) {
  PROVIDERS = Object.fromEntries((list || []).map((p) => [p.id, p]));
  $("#provider-select").innerHTML = (list || []).map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join("");
}

function fillSettings(c) {
  const f = form.elements;
  savedProvider = c.provider;
  f.api_key.value = "";
  f.api_key.dataset.saved = c.api_key_set ? c.api_key_hint || "đã lưu" : "";
  f.omni_token.value = "";
  f.omni_token.placeholder = c.omni_token_set ? `Đã lưu (${c.omni_token_hint}) — để trống nếu không đổi` : "để trống nếu server không cần token";
  f.provider.value = c.provider || "custom";
  f.base_url.value = c.base_url;
  $("#models").innerHTML = "";
  f.model.value = c.model;
  f.thinking.checked = c.thinking;
  f.tts.value = c.tts;
  f.voice.value = c.voice;
  f.omni_url.value = c.omni_url;
  f.asr_url.value = c.asr_url || "";
  f.asr_token.value = "";
  f.asr_token.placeholder = c.asr_token_set ? `Đã lưu (${c.asr_token_hint}) — để trống nếu không đổi` : "để trống nếu server trên máy này";
  for (const k of ["sps", "max_rate", "max_slow", "lookahead", "price_in", "price_out", "usd_vnd", "port", "concurrency", "data_dir", "cookies_browser"]) f[k].value = c[k] ?? "";
  syncSettingsUi();
  saved = snapshot();
  dirty();
}

function snapshot() {
  const f = form.elements;
  return JSON.stringify(["api_key", "provider", "base_url", "model", "thinking", "tts", "voice", "omni_url", "omni_token", "asr_url", "asr_token", "sps", "max_rate",
    "max_slow", "lookahead", "price_in", "price_out", "usd_vnd", "port", "concurrency", "data_dir", "cookies_browser"].map((k) => f[k].type === "checkbox" ? f[k].checked : f[k].value));
}
const dirty = () => $("#savebar").classList.toggle("on", saved !== null && snapshot() !== saved);

function syncSettingsUi() {
  const f = form.elements;
  const p = PROVIDERS[f.provider.value] || {};
  // base URL: hiện khi tuỳ chỉnh / Ollama (đổi cổng, máy khác); nhà cung cấp lớn thì ẩn cho gọn
  $("#base-url-field").classList.toggle("hidden", !["custom", "ollama", "colab"].includes(f.provider.value));
  if (f.provider.value === "colab" && !f.base_url.value) f.base_url.placeholder = "https://….trycloudflare.com/v1";
  $("#thinking-field").classList.toggle("hidden", !PROV_URL().includes("dashscope"));
  const sameKey = f.provider.value === savedProvider && f.api_key.dataset.saved;
  f.api_key.placeholder = p.no_key ? "không cần key" : sameKey ? `Đã lưu (${f.api_key.dataset.saved}) — để trống nếu không đổi` : "dán API key của nhà cung cấp này";
  $("#api_key_hint").textContent = !p.no_key && !sameKey && f.api_key.dataset.saved && !f.api_key.value
    ? "Đổi nhà cung cấp thì cần dán key của nhà cung cấp mới." : "";
  $("#key-link").textContent = p.key_url ? "Lấy key ↗" : "";
  $("#key-link").dataset.url = p.key_url || "";
  $$("#tts-seg button").forEach((b) => b.classList.toggle("on", b.dataset.v === f.tts.value));
  $$("#voices button").forEach((b) => b.classList.toggle("on", b.dataset.v === f.voice.value));
  const omni = f.tts.value === "omnivoice";
  $("#omni-fields").classList.toggle("hidden", !omni);
  $("#omni-foot").classList.toggle("hidden", !omni);
  $("#edge-fields").classList.toggle("hidden", omni);
  const out = (k, v) => ($(`output[data-for="${k}"]`).textContent = v);
  out("max_rate", `+${f.max_rate.value}%`);
  out("max_slow", `−${f.max_slow.value}%`);
  const la = +f.lookahead.value;
  out("lookahead", la ? `${Math.round(la / 60)} phút` : "cả video");
}

form.addEventListener("input", (e) => {
  if (e.target.name === "provider") {
    const p = PROVIDERS[e.target.value] || {};
    const f = form.elements;
    if (p.base_url || e.target.value === "custom") f.base_url.value = p.base_url || "";
    f.model.value = p.model || "";
    $("#models").innerHTML = "";
    $("#models-hint").textContent = p.hint || "Bấm Lấy danh sách để xem model của nhà cung cấp này.";
    if (e.target.value === "colab" && +f.concurrency.value > 2) f.concurrency.value = 2; // 1 GPU T4: 2 lượt song song
  }
  syncSettingsUi();
  dirty();
});
$("#tts-seg").onclick = (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  form.elements.tts.value = b.dataset.v;
  syncSettingsUi();
  dirty();
};
$("#voices").onclick = (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  form.elements.voice.value = b.dataset.v;
  syncSettingsUi();
  dirty();
};
$$("[data-reveal]").forEach((b) => (b.onclick = () => {
  const i = form.elements[b.dataset.reveal];
  i.type = i.type === "password" ? "text" : "password";
}));
$("#discard").onclick = () => fillSettings(INFO.config);
$("#pick-dir").onclick = async () => {
  const py = window.pywebview?.api;
  if (!py?.pick_folder) return toast("Dán đường dẫn thư mục vào ô bên cạnh", "info");
  const p = await py.pick_folder();
  if (p) { form.elements.data_dir.value = p; dirty(); }
};

function formData() {
  const f = form.elements;
  return {
    api_key: f.api_key.value.trim(),
    provider: f.provider.value,
    base_url: f.base_url.value.trim(),
    model: f.model.value.trim(),
    thinking: f.thinking.checked,
    tts: f.tts.value,
    voice: f.voice.value,
    omni_url: f.omni_url.value.trim(),
    asr_url: f.asr_url.value.trim(),
    asr_token: f.asr_token.value.trim(),
    omni_token: f.omni_token.value.trim(),
    sps: +f.sps.value || 0,
    max_rate: +f.max_rate.value,
    max_slow: +f.max_slow.value,
    lookahead: +f.lookahead.value,
    price_in: +f.price_in.value,
    price_out: +f.price_out.value,
    usd_vnd: +f.usd_vnd.value,
    port: +f.port.value,
    concurrency: +f.concurrency.value,
    cookies_browser: f.cookies_browser.value,
    data_dir: f.data_dir.value.trim(),
  };
}

form.onsubmit = async (e) => {
  e.preventDefault();
  try {
    const r = await api("/api/admin/config", { method: "POST", body: formData() });
    INFO = { ...INFO, ...r };
    USD_VND = INFO.config.usd_vnd;
    fillSettings(INFO.config);
    $("#onboard").classList.toggle("hidden", INFO.config.llm_ready);
    $("#nav-warn").classList.toggle("hidden", INFO.config.llm_ready);
    toast("Đã lưu cài đặt");
    if (r.restart_required) toast("Đổi cổng / thư mục dữ liệu: mở lại ứng dụng để áp dụng", "info", 6000);
    setTimeout(pollStatus, 400);
  } catch (err) {
    let msg = err.message;
    try { msg = JSON.parse(msg).error || msg; } catch {}
    toast(msg, "bad", 5000);
  }
};

async function runTest(btn, out, path, body) {
  btn.disabled = true;
  out.className = "test-out";
  out.textContent = "Đang kiểm tra…";
  try {
    const r = await api(path, { method: "POST", body });
    out.className = `test-out ${r.ok ? "ok" : "bad"}`;
    return r;
  } catch (e) {
    out.className = "test-out bad";
    return { ok: false, error: e.message };
  } finally {
    btn.disabled = false;
  }
}
$("#key-link").onclick = (e) => {
  e.preventDefault();
  if (e.target.dataset.url) openThing("url", { url: e.target.dataset.url });
};
$("#load-models").onclick = async () => {
  const d = formData();
  const b = $("#load-models");
  b.disabled = true;
  $("#models-hint").textContent = "Đang hỏi nhà cung cấp…";
  try {
    const r = await api("/api/admin/models", { method: "POST", body: { api_key: d.api_key, base_url: d.base_url } });
    if (!r.ok) throw new Error(r.error);
    $("#models").innerHTML = r.models.map((m) => `<option value="${esc(m)}">`).join("");
    $("#models-hint").textContent = `${r.models.length} model — bấm vào ô Model để chọn (hoặc gõ vài chữ để lọc).`;
    form.elements.model.focus();
  } catch (e) {
    $("#models-hint").textContent = `Không lấy được danh sách: ${e.message}`;
  } finally {
    b.disabled = false;
  }
};
$("#test-llm").onclick = async () => {
  const d = formData();
  const out = $("#test-llm-out");
  const r = await runTest($("#test-llm"), out, "/api/admin/test-llm", { api_key: d.api_key, base_url: d.base_url, model: d.model, thinking: d.thinking });
  out.textContent = r.ok ? `✓ Kết nối được (${r.ms} ms): “${r.reply}”` : `✗ ${r.error}`;
};
$("#test-asr").onclick = async () => {
  const d = formData();
  const out = $("#test-asr-out");
  const r = await runTest($("#test-asr"), out, "/api/admin/test-asr", { asr_url: d.asr_url, asr_token: d.asr_token });
  out.textContent = r.ok
    ? `✓ Server chạy (${r.ms} ms) · ${r.info.model} trên ${r.info.device}${r.info.loaded ? "" : " · nạp model ở lần dùng đầu"}`
    : `✗ ${r.error}`;
};
$("#test-omni").onclick = async () => {
  const d = formData();
  const out = $("#test-omni-out");
  const r = await runTest($("#test-omni"), out, "/api/admin/test-omni", { omni_url: d.omni_url, omni_token: d.omni_token });
  out.textContent = r.ok ? `✓ Server chạy (${r.ms} ms) · giọng ${r.voice_id || "?"}` : `✗ ${r.error}`;
};

// ---------- extension ----------
$("#ext-copy").onclick = () => copyText($("#ext-path").textContent);
$("#ext-open").onclick = () => openThing("extension");
$("#open-yt").onclick = () => openThing("url", { url: "https://www.youtube.com" });

// ---------- nhật ký ----------
let logN = 0;
let logLines = [];
function logClass(line) {
  if (/lỗi|error|!|Traceback|failed/i.test(line)) return "err";
  if (/tạm dùng|chưa đo|cảnh báo|warn/i.test(line)) return "warn";
  if (/xong|đã lưu|ready/i.test(line)) return "ok";
  return "";
}
function renderLogs(append) {
  const q = $("#log-q").value.trim().toLowerCase();
  const con = $("#console");
  const stick = con.scrollTop + con.clientHeight > con.scrollHeight - 30;
  const rows = (append || logLines).filter((l) => !q || l.line.toLowerCase().includes(q)).map((l) => {
    const t = new Date(l.t * 1000).toLocaleTimeString("vi-VN");
    const m = l.line.match(/^(\[[^\]]+\])(.*)$/);
    const body = m ? `<span class="tag">${esc(m[1])}</span>${esc(m[2])}` : esc(l.line);
    return `<div class="l ${logClass(l.line)}"><span class="t">${t}</span>${body}</div>`;
  }).join("");
  if (append) con.insertAdjacentHTML("beforeend", rows);
  else con.innerHTML = rows || `<div class="l t">Chưa có hoạt động.</div>`;
  if (stick || !append) con.scrollTop = con.scrollHeight;
}
async function pollLogs() {
  try {
    const r = await api(`/api/admin/logs?since=${logN}`);
    if (r.lines.length) {
      logN = r.lines[r.lines.length - 1].n;
      const first = !logLines.length;
      logLines.push(...r.lines);
      if (logLines.length > 1500) logLines = logLines.slice(-1000);
      if (page === "logs") renderLogs(first || $("#log-q").value ? null : r.lines);
    } else if (page === "logs" && !logLines.length) renderLogs();
  } catch {}
}
$("#log-q").oninput = () => renderLogs();
$("#log-clear").onclick = () => { logLines = []; renderLogs(); };

// ---------- khởi động ----------
(async function boot() {
  setTheme(localStorage.getItem("ytdub-theme") || "dark");
  paintIcons();
  if (!KEY) {
    document.body.innerHTML = `<div class="empty"><h3>Thiếu khoá truy cập</h3><p class="muted">Mở giao diện từ ứng dụng dubAvid.</p></div>`;
    return;
  }
  try {
    await loadInfo();
  } catch (e) {
    toast(`Không kết nối được server: ${e.message}`, "bad", 8000);
    return;
  }
  await pollStatus();
  refreshHome();
  if (!INFO.config.llm_ready) go("settings");
  setInterval(pollStatus, 2000);
  setInterval(() => page === "logs" && pollLogs(), 1500);
  setInterval(() => page === "home" && renderUsage(), 30000);
  setInterval(() => {
    if ($("#drawer").classList.contains("on")) return;
    if (page === "home") refreshHome();
    else if (page === "library") loadLibrary(true);
  }, 45000);
  pollLogs();
})();

// =====================================================================
// Dịch video (offline) + xuất video từ bản xem trực tiếp
// =====================================================================
const XDEF = { sub: "bi", size: 100, pos: 5, box: false, height: 720, orig: 1, voice: 1, duck: true, until: 0, only_done: true, lang: "auto", src: "auto" };
let XSAVED = {};
const ytId = (s) => {
  s = (s || "").trim();
  if (/^[\w-]{11}$/.test(s)) return s;
  const m = s.match(/(?:v=|\/shorts\/|youtu\.be\/|\/embed\/|\/live\/)([\w-]{11})/);
  return m ? m[1] : null;
};

function optsHtml(kind) {
  const chip = (k, v, t) => `<button type="button" data-set="${k}" data-v="${v}">${t}</button>`;
  return `
  <div class="xsec"><span class="xlab">Phụ đề trên video</span>
    <div class="chips wide4" data-group="sub">${chip("sub", "bi", "Song ngữ")}${chip("sub", "vi", "Tiếng Việt")}${chip("sub", "en", "Tiếng gốc")}${chip("sub", "none", "Không")}</div></div>
  ${kind === "offline" ? `<div class="xrow">
    <div class="xsec"><span class="xlab">Ngôn ngữ gốc</span>
      <select class="select" data-k="lang">${Object.entries(LANGS).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select></div>
    <div class="xsec"><span class="xlab">Lấy lời nói từ</span>
      <select class="select" data-k="src"><option value="auto">Phụ đề nếu có</option><option value="asr">Whisper nghe</option></select></div>
  </div>` : ""}
  <div class="xsec subonly"><span class="xlab">Cỡ chữ <output data-out="size"></output></span><input type="range" data-k="size" min="60" max="180" step="5"></div>
  <div class="xsec subonly"><span class="xlab">Cách mép dưới <output data-out="pos"></output></span><input type="range" data-k="pos" min="2" max="35" step="1"></div>
  <label class="toggle subonly"><input type="checkbox" data-k="box"><span class="sw"></span><span><b>Nền tối sau chữ</b><small class="muted">Dễ đọc hơn trên hình sáng.</small></span></label>
  <div class="xrow">
    <div class="xsec"><span class="xlab">Chất lượng</span>
      <select class="select" data-k="height"><option value="480">480p · nhẹ</option><option value="720">720p · HD</option><option value="1080">1080p · Full HD</option></select></div>
    ${kind === "offline"
      ? `<div class="xsec"><span class="xlab">Độ dài</span><select class="select" data-k="until"><option value="0">Cả video</option><option value="60">Thử 1 phút đầu</option><option value="180">3 phút đầu</option><option value="600">10 phút đầu</option></select></div>`
      : ""}
  </div>
  <div class="xsec"><span class="xlab">Tiếng gốc <output data-out="orig"></output></span><input type="range" data-k="orig" min="0" max="1.5" step="0.05"></div>
  <div class="xsec"><span class="xlab">Giọng Việt <output data-out="voice"></output></span><input type="range" data-k="voice" min="0.5" max="2" step="0.05"></div>
  <label class="toggle"><input type="checkbox" data-k="duck"><span class="sw"></span><span><b>Tự giảm tiếng gốc khi có giọng Việt</b><small class="muted">Giữ nhạc nền lúc không nói.</small></span></label>
  ${kind === "export"
    ? `<label class="toggle" id="x-only"><input type="checkbox" data-k="only_done"><span class="sw"></span><span><b>Chỉ xuất tới chỗ đã dịch</b><small class="muted">Tắt: phần chưa dịch giữ tiếng gốc.</small></span></label>`
    : ""}`;
}

function bindOpts(root, kind, onStyle) {
  root.innerHTML = optsHtml(kind);
  const st = { ...XDEF, ...XSAVED };
  const sync = () => {
    $$("[data-set]", root).forEach((b) => b.classList.toggle("on", String(st[b.dataset.set]) === b.dataset.v));
    $$("[data-k]", root).forEach((el) => {
      const v = st[el.dataset.k];
      if (el.type === "checkbox") el.checked = !!v; else el.value = v;
    });
    const out = (k, t) => { const o = $(`[data-out="${k}"]`, root); if (o) o.textContent = t; };
    out("size", `${st.size}%`);
    out("pos", `${st.pos}%`);
    out("orig", st.orig ? `${Math.round(st.orig * 100)}%` : "tắt");
    out("voice", `${Math.round(st.voice * 100)}%`);
    $$(".subonly", root).forEach((el) => el.classList.toggle("dim", st.sub === "none"));
  };
  root.addEventListener("click", (e) => {
    const b = e.target.closest("[data-set]");
    if (!b) return;
    st[b.dataset.set] = b.dataset.v;
    sync();
    onStyle();
  });
  root.addEventListener("input", (e) => {
    const el = e.target.closest("[data-k]");
    if (!el) return;
    const k = el.dataset.k;
    st[k] = el.type === "checkbox" ? el.checked : (["sub", "lang", "src"].includes(k) ? el.value : +el.value);
    sync();
    if (["size", "pos", "box", "lang", "src"].includes(k)) onStyle();
  });
  sync();
  paintIcons(root);
  return st;
}

// ---- ảnh xem trước (ffmpeg/libass ở server, giống hệt video ra)
function previewer(box) {
  let timer = null, seq = 0, url = null;
  return (vid, st) => {
    clearTimeout(timer);
    box.classList.add("loading");
    timer = setTimeout(async () => {
      const my = ++seq;
      try {
        const r = await fetch("/api/admin/preview", {
          method: "POST",
          headers: { "X-Ytdub-Admin": KEY, "Content-Type": "application/json" },
          body: JSON.stringify({ vid, style: { sub: st.sub, size: st.size, pos: st.pos, box: st.box, lang: st._lang || "en" } }),
        });
        if (!r.ok) throw new Error(await r.text());
        const b = await r.blob();
        if (my !== seq) return;
        if (url) URL.revokeObjectURL(url);
        url = URL.createObjectURL(b);
        $("img", box).src = url;
      } catch (e) {
        if (my === seq) toast(`Không vẽ được xem trước: ${e.message}`, "bad");
      } finally {
        if (my === seq) box.classList.remove("loading");
      }
    }, 220);
  };
}

// ---- trang Dịch video
let DUB = null; // {vid, info}
let dubSt = null;
const dubPrev = previewer($("#dub-prev"));
// có phải nghe bằng Whisper không: nguồn không phải YouTube, YouTube không có phụ đề Anh, hoặc người dùng chọn
const willAsr = () => !!DUB && (!DUB.info.is_youtube || !DUB.info.has_en || dubSt.src === "asr"
  || !["auto", "en"].includes(dubSt.lang));
// ngôn ngữ cho ảnh xem trước: chọn tay; tự nhận → phụ đề YouTube là Anh, còn lại đoán Trung
const dubLang = () => (dubSt.lang !== "auto" ? dubSt.lang : !DUB || !willAsr() ? "en" : "zh");

function dubNote() {
  if (!DUB) return;
  const asr = willAsr();
  const ok = !asr || DUB.info.asr_ready;
  $("#dub-start").disabled = !ok;
  const voice = `giọng ${INFO.config.tts === "omnivoice" ? "OmniVoice" : "edge-tts"} · dịch bằng ${INFO.config.model}`;
  $("#dub-start-note").textContent = !ok
    ? "Video không có phụ đề: nhập địa chỉ server Whisper trong Cài đặt."
    : asr
      ? `Whisper nghe ${dubSt.lang === "auto" ? "(tự nhận ngôn ngữ)" : LANGS[dubSt.lang].toLowerCase()} → ${voice}.`
      : `Dùng phụ đề YouTube → ${voice}.`;
}

const dubRefresh = () => {
  if (!dubSt) return;
  dubSt._lang = dubLang();
  dubPrev(DUB?.vid || ytId($("#dub-url").value), dubSt);
  dubNote();
};

function initDub() {
  dubSt = bindOpts($("#dub-opts"), "offline", dubRefresh);
  dubRefresh();
}

function dubInfoHtml(x) {
  const k = x.known;
  const src = x.is_youtube && x.has_en
    ? `<span class="pill ok">Phụ đề ${x.caption_kind === "manual" ? "do người làm" : "tự động"} (${esc(x.caption_lang)})</span>`
    : `<span class="pill info">Không có phụ đề · Whisper sẽ nghe lời nói</span>`;
  const plat = x.is_youtube ? "" : `<span class="pill">${esc(PLATFORM(x.platform))}</span>`;
  const knownHtml = k && k.has_live
    ? `<span class="pill info">Đã xem trực tiếp ${Math.round(k.progress * 100)}% — có thể xuất ngay ở Thư viện</span>` : "";
  return `<img src="${thumb(x.vid)}" alt="" onerror="this.style.visibility='hidden'">
    <div><div class="vi-title">${esc(x.title || x.vid)}</div>
    <div class="vi-meta"><span>${esc(x.author)}</span>${x.duration ? `<span>${fmtDur(x.duration)}</span>` : ""}</div>
    <div class="vi-pills">${plat}${src}${knownHtml}</div></div>`;
}

async function dubCheck() {
  const url = $("#dub-url").value.trim();
  if (!url) return;
  const vid = ytId(url);
  const img = vid ? `<img src="${thumb(vid)}" alt="">` : `<img alt="">`;
  $("#dub-check").disabled = true;
  $("#dub-start").disabled = true;
  $("#dub-info").classList.remove("hidden");
  $("#dub-info").innerHTML = `${img}<div class="muted">Đang đọc thông tin video…</div>`;
  try {
    const r = await api("/api/admin/probe", { method: "POST", body: { url } });
    if (!r.ok) throw new Error(r.error);
    if (r.thumbnail && !r.is_youtube) THUMBS[r.vid] = r.thumbnail;
    DUB = { vid: r.vid, info: r };
    $("#dub-info").innerHTML = dubInfoHtml(r);
    dubRefresh();
  } catch (e) {
    DUB = null;
    $("#dub-info").innerHTML = `${img}<div class="err">${esc(e.message)}</div>`;
  } finally {
    $("#dub-check").disabled = false;
  }
}
$("#dub-check").onclick = dubCheck;
$("#dub-url").addEventListener("keydown", (e) => e.key === "Enter" && dubCheck());
$("#dub-url").addEventListener("input", () => {
  DUB = null;
  $("#dub-start").disabled = true;
  $("#dub-start-note").textContent = "Dán link (hoặc chọn file video) rồi bấm Kiểm tra.";
});
$("#dub-url").addEventListener("paste", () => setTimeout(dubCheck, 50));
$("#dub-paste").onclick = async () => {
  try {
    $("#dub-url").value = (await navigator.clipboard.readText()).trim();
    dubCheck();
  } catch {
    toast("Bấm vào ô rồi Ctrl+V", "info");
  }
};
$("#dub-file").onclick = async () => {
  const py = window.pywebview?.api;
  if (!py?.pick_video) return toast("Dán đường dẫn file video vào ô, ví dụ /home/ban/Videos/a.mp4", "info", 5000);
  const p = await py.pick_video();
  if (!p) return;
  $("#dub-url").value = p;
  dubCheck();
};
$("#open-out").onclick = () => openThing("out");

async function startJob(body) {
  try {
    const r = await api("/api/admin/jobs", { method: "POST", body });
    if (!r.ok) throw new Error(r.error);
    XSAVED = { ...XSAVED, ...body.opts };
    toast("Đã thêm vào hàng đợi");
    pollJobs();
    return true;
  } catch (e) {
    let m = e.message;
    try { m = JSON.parse(m).error || m; } catch {}
    toast(m, "bad", 5000);
    return false;
  }
}
$("#dub-start").onclick = async () => {
  if (!DUB) return;
  const { _lang, ...opts } = dubSt;
  if (await startJob({ kind: "offline", vid: DUB.vid, title: DUB.info.title, opts })) {
    $("#job-list").scrollIntoView({ behavior: "smooth", block: "start" });
  }
};

// ---- hàng đợi
let JOBS = [];
const seenDone = new Set();
const STATE = { queued: "Đang chờ", running: "Đang làm", done: "Xong", error: "Lỗi", cancelled: "Đã huỷ",
  nospeech: "Không có lời nói" };
function jobHtml(j) {
  const pct = Math.round(j.progress * 100);
  const live = j.state === "running" || j.state === "queued";
  const took = j.finished && j.started ? fmtDur(j.finished - j.started) : j.started ? fmtDur(Date.now() / 1000 - j.started) : "";
  const tag = j.kind === "export" ? "Từ bản xem trực tiếp" : "Dịch mới";
  const sub = { bi: "song ngữ", vi: "phụ đề Việt", en: "phụ đề Anh", none: "không phụ đề" }[j.opts.sub || "bi"];
  return `<div class="job ${j.state}" data-jid="${j.id}">
    <img src="${thumb(j.vid)}" alt="" onerror="this.style.visibility='hidden'">
    <div class="job-main">
      <div class="job-title">${esc(j.title || j.vid)}</div>
      <div class="job-sub"><span class="pill">${tag}</span><span>${j.opts.height || 720}p · ${sub}${j.opts.until ? ` · ${fmtDur(j.opts.until)} đầu` : ""}</span>
        <span class="st">${esc(j.state === "running" ? j.stage : STATE[j.state])}</span>${took ? `<span>${took}</span>` : ""}</div>
      ${live ? `<div class="progress ${j.busy ? "busy" : ""}"><span style="width:${Math.max(pct, 2)}%"></span></div>` : ""}
      ${j.error ? `<div class="err small">${esc(j.error)}</div>` : ""}${j.note ? `<div class="${j.state === "nospeech" ? "muted" : "warn"} small">${esc(j.note)}</div>` : ""}
    </div>
    <div class="job-act">
      ${live ? `<span class="pct">${pct}%</span><button class="btn ghost sm" data-ja="cancel"><i data-icon="stop"></i>Huỷ</button>` : ""}
      ${j.state === "done" ? `<button class="btn primary sm" data-ja="open"><i data-icon="play"></i>Mở video</button><button class="btn ghost sm" data-ja="folder" title="Mở thư mục"><i data-icon="folder"></i></button>` : ""}
      ${["error", "cancelled"].includes(j.state) ? `<button class="btn sm" data-ja="retry"><i data-icon="refresh"></i>Làm lại</button>` : ""}
      ${!live ? `<button class="icon-btn" data-ja="remove" title="Bỏ khỏi danh sách"><i data-icon="x"></i></button>` : ""}
    </div></div>`;
}

async function pollJobs() {
  try {
    const r = await api("/api/admin/jobs");
    JOBS = r.jobs;
    for (const j of JOBS) if (j.thumb) THUMBS[j.vid] = j.thumb;
    if (!dubSt) { XSAVED = r.defaults || {}; initDub(); }
  } catch { return; }
  for (const j of JOBS) {
    if (j.state === "done" && !seenDone.has(j.id)) {
      if (JOBS_INIT) toast(`Xong: ${j.title || j.vid}`, "ok", 6000);
      seenDone.add(j.id);
    }
  }
  JOBS_INIT = true;
  const active = JOBS.filter((j) => j.state === "running" || j.state === "queued").length;
  $("#nav-jobs").textContent = active || "";
  $("#job-list").innerHTML = JOBS.length ? JOBS.map(jobHtml).join("")
    : `<div class="placeholder">Chưa có video nào. Dán link ở trên để bắt đầu.</div>`;
  paintIcons($("#job-list"));
  if (page === "home") renderActive();
}
let JOBS_INIT = false;
$("#job-list").onclick = async (e) => {
  const b = e.target.closest("[data-ja]");
  if (!b) return;
  const jid = b.closest(".job").dataset.jid;
  const a = b.dataset.ja;
  if (a === "open") return openThing("job", { id: jid });
  if (a === "folder") return openThing("job-folder", { id: jid });
  try {
    if (a === "cancel") await api(`/api/admin/jobs/${jid}/cancel`, { method: "POST", body: {} });
    if (a === "retry") await api(`/api/admin/jobs/${jid}/retry`, { method: "POST", body: {} });
    if (a === "remove") await api(`/api/admin/jobs/${jid}`, { method: "DELETE" });
  } catch (err) { toast(err.message, "bad"); }
  pollJobs();
};

// việc đang chạy cũng hiện ở Tổng quan → Đang xử lý
const _renderActive = renderActive;
renderActive = function () {
  _renderActive();
  const run = JOBS.filter((j) => j.state === "running" || j.state === "queued");
  if (!run.length) return;
  const html = run.map((j) => `<div class="act" data-goto="dub"><img src="${thumb(j.vid)}" alt="">
    <div><div class="act-title">${esc(j.title || j.vid)}</div>
    <div class="act-sub"><span>Xuất video · ${esc(j.state === "queued" ? "đang chờ" : j.stage)}</span><span>${Math.round(j.progress * 100)}%</span></div>
    <div class="progress ${j.busy ? "busy" : ""}"><span style="width:${Math.max(2, j.progress * 100)}%"></span></div></div></div>`).join("");
  const box = $("#active-list");
  if (box.querySelector(".placeholder")) box.innerHTML = html; else box.insertAdjacentHTML("beforeend", html);
  $("#active-hint").textContent = "";
};

// ---- xuất video từ Thư viện
let xSt = null;
const xPrev = previewer($("#x-prev"));
$("#d-render").onclick = () => {
  if (!CUR) return;
  if (!CUR.has_live) return toast("Video này chưa có bản xem trực tiếp", "info");
  const pct = Math.round(CUR.progress * 100);
  $("#x-sub").textContent = `${CUR.title || CUR.id} · đã dịch ${pct}%${CUR.duration ? ` của ${fmtDur(CUR.duration)}` : ""}`;
  XSAVED.only_done = CUR.progress < 0.98;
  xSt = bindOpts($("#x-opts"), "export", () => xPrev(CUR.id, xSt));
  $("#x-only").classList.toggle("hidden", CUR.progress >= 0.98);
  $("#xmodal").classList.remove("hidden");
  xPrev(CUR.id, xSt);
};
const xClose = () => $("#xmodal").classList.add("hidden");
$("#x-close").onclick = $("#x-no").onclick = xClose;
$("#x-yes").onclick = async () => {
  if (!CUR || !xSt) return;
  const opts = { ...xSt };
  if (CUR.progress >= 0.98) opts.only_done = false;
  if (await startJob({ kind: "export", vid: CUR.id, title: CUR.title, opts })) {
    xClose();
    closeDrawer();
    go("dub");
  }
};

// trang Dịch video: hỏi hàng đợi thường xuyên khi có việc chạy
const _go = go;
go = function (p) {
  _go(p);
  if (p === "dub") { pollJobs(); setTimeout(() => $("#dub-url").focus(), 50); }
};
pollJobs();
setInterval(() => {
  const active = JOBS.some((j) => j.state === "running" || j.state === "queued");
  if (active || page === "dub") pollJobs();
}, 1500);

// =====================================================================
// Máy chủ: LLM / STT / TTS — chạy trên máy này hoặc Google Colab
// =====================================================================
let SRV = null;
let srvKind = "llm";
const srvPick = {}; // lựa chọn đang chọn trong form (model / giọng) theo dịch vụ
const SRV_INFO = {
  llm: { name: "LLM dịch", local: "Ollama + model mở. Cần GPU NVIDIA ≥ 6 GB cho tốc độ dùng được." },
  stt: { name: "Whisper", local: "faster-whisper (~1–2 GB thư viện + 1.6 GB model). GPU nhanh, CPU chậm." },
  tts: { name: "OmniVoice", local: "torch + OmniVoice (~5 GB). Cần GPU NVIDIA ≥ 8 GB." },
};
const RUNNING = (s) => ["installing", "starting"].includes(s.state);

function srvBadge(kind) {
  const s = SRV.services[kind];
  const mode = SRV.modes[kind];
  if (s.state === "running") return ["run", "Máy này ✓"];
  if (RUNNING(s)) return ["busy", s.progress != null ? `${Math.round(s.progress * 100)}%` : "Đang chạy…"];
  if (s.state === "error") return ["bad", "Lỗi"];
  if (mode === "colab") return ["colab", "Colab"];
  return ["", kind === "llm" && !["local", "colab"].includes(SRV.current.llm.provider) ? "API" : kind === "tts" && SRV.current.tts.engine !== "omnivoice" ? "edge-tts" : "—"];
}

function srvNow(kind) {
  const c = SRV.current;
  if (kind === "llm") {
    const p = (PROVIDERS[c.llm.provider]?.name || c.llm.provider || "?");
    return `Đang dùng: <b>${esc(p)}</b> · model <b>${esc(c.llm.model)}</b>`;
  }
  if (kind === "stt") return `Đang dùng: <b>${esc(c.stt.url || "chưa có")}</b>`;
  return c.tts.engine === "omnivoice" ? `Đang dùng: <b>OmniVoice</b> ở <b>${esc(c.tts.url || "?")}</b>`
    : "Đang dùng: <b>edge-tts</b> (miễn phí, không cần máy chủ). Chạy OmniVoice để có giọng tự nhiên hơn.";
}

function localForm(kind) {
  const prev = srvPick[kind] || {};
  if (kind === "llm") {
    const cur = prev.model || (SRV.current.llm.provider === "local" ? SRV.current.llm.model : SRV.llm_recommend);
    return `<div class="srv-choice">${SRV.llm_models.map((m) => `<label><input type="radio" name="srv-model" value="${m.id}" ${m.id === cur ? "checked" : ""}>
      <span><b>${m.name}</b> · ${m.size} GB<small>${esc(m.note)} · cần ~${m.vram} GB VRAM</small></span>${m.id === SRV.llm_recommend ? "<em>Hợp máy này</em>" : ""}</label>`).join("")}</div>`;
  }
  if (kind === "stt") {
    const cur = prev.model || "large-v3-turbo";
    return `<label class="field"><span>Model Whisper</span><select class="select" id="srv-stt-model">${SRV.stt_models.map((m) =>
      `<option ${m === cur ? "selected" : ""}>${m}</option>`).join("")}</select><small class="muted">large-v3-turbo: nhanh, chính xác gần bằng large-v3.</small></label>`;
  }
  const cur = prev.voice || "vi-VN-HoaiMyNeural";
  return `<div class="srv-choice">${Object.entries(SRV.tts_voices).map(([v, n]) => `<label><input type="radio" name="srv-voice" value="${v}" ${v === cur ? "checked" : ""}>
    <span><b>${esc(n)}</b><small>Giọng mẫu để OmniVoice bắt chước</small></span></label>`).join("")}</div>`;
}

function readPick(kind) {
  if (kind === "llm") return { model: $('input[name="srv-model"]:checked')?.value };
  if (kind === "stt") return { model: $("#srv-stt-model")?.value };
  return { voice: $('input[name="srv-voice"]:checked')?.value };
}

let srvFormKind = null;
function renderServers() {
  if (!SRV) return;
  const g = SRV.gpu;
  $("#gpu-pill").innerHTML = g.nvidia ? `GPU: <b>${esc(g.name)}</b>${g.vram ? ` · ${g.vram} GB` : ""}` : "Không thấy GPU NVIDIA · chạy local sẽ rất chậm";
  for (const k of ["llm", "stt", "tts"]) {
    const [cls, txt] = srvBadge(k);
    const el = $(`.st[data-st="${k}"]`);
    el.className = `st ${cls}`;
    el.textContent = txt;
  }
  $$("#srv-tabs button").forEach((b) => b.classList.toggle("on", b.dataset.k === srvKind));
  const anyRun = Object.values(SRV.services).some((s) => s.state === "running" || RUNNING(s));
  $("#nav-srv").classList.toggle("hidden", !anyRun);

  const s = SRV.services[srvKind];
  $("#srv-now").innerHTML = srvNow(srvKind);
  $("#local-sub").textContent = SRV_INFO[srvKind].local;
  if (srvFormKind !== srvKind) { // đổi tab mới vẽ lại form (giữ lựa chọn đang chọn khi chỉ cập nhật trạng thái)
    $("#local-form").innerHTML = localForm(srvKind);
    srvFormKind = srvKind;
    $("#colab-text").value = "";
    $("#colab-out").textContent = "";
  }
  const busy = RUNNING(s);
  const on = s.state === "running";
  $("#local-run").classList.toggle("hidden", !busy && !on);
  $("#local-run").classList.toggle("done", on);
  $("#local-stage").textContent = s.stage;
  $("#local-pct").textContent = busy && s.progress != null ? `${Math.round(s.progress * 100)}%` : "";
  const bar = $("#local-bar");
  bar.classList.toggle("hidden", on);
  bar.classList.toggle("busy", busy && s.progress == null);
  $("span", bar).style.width = `${Math.max(3, (s.progress ?? 1) * 100)}%`;
  $("#local-err").classList.toggle("hidden", s.state !== "error");
  $("#local-err").textContent = s.error;
  $("#local-start").classList.toggle("hidden", busy || on);
  $("#local-start span").textContent = SRV.installed[srvKind] ? "Chạy" : "Cài & chạy";
  $("#local-stop").classList.toggle("hidden", !busy && !(on && (s.ours || srvKind === "llm")));
  $$("#local-form input, #local-form select").forEach((x) => (x.disabled = busy || on));
  const log = $("#local-log");
  if (!log.classList.contains("hidden")) {
    const stick = log.scrollTop + log.clientHeight > log.scrollHeight - 20;
    log.textContent = s.log.join("\n") || "(chưa có gì)";
    if (stick) log.scrollTop = log.scrollHeight;
  }
  $("#opt-local").classList.toggle("active", on || busy);
  $("#opt-colab").classList.toggle("active", !on && !busy && SRV.modes[srvKind] === "colab");
}

async function pollServers() {
  const before = SRV ? Object.fromEntries(Object.entries(SRV.services).map(([k, s]) => [k, s.state])) : {};
  try {
    SRV = await api("/api/admin/servers");
  } catch {
    return;
  }
  // vừa chạy xong → cấu hình (model / địa chỉ) đã đổi ở server → nạp lại cho trang Cài đặt + Tổng quan
  if (Object.entries(SRV.services).some(([k, s]) => s.state === "running" && before[k] && before[k] !== "running")) {
    await loadInfo().catch(() => {});
    toast("Máy chủ đã chạy — cấu hình đã cập nhật");
  }
  renderServers();
}

$("#srv-tabs").onclick = (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  srvKind = b.dataset.k;
  $("#colab-link").hidden = true;
  renderServers();
};
$("#local-form").addEventListener("change", () => (srvPick[srvKind] = readPick(srvKind)));
$("#local-start").onclick = async () => {
  const r = await api(`/api/admin/servers/${srvKind}/start`, { method: "POST", body: readPick(srvKind) }).catch((e) => ({ ok: false, error: e.message }));
  if (!r.ok) toast(r.error, "bad", 6000);
  pollServers();
};
$("#local-stop").onclick = async () => {
  await api(`/api/admin/servers/${srvKind}/stop`, { method: "POST", body: {} }).catch(() => {});
  pollServers();
};
$("#local-log-btn").onclick = () => {
  $("#local-log").classList.toggle("hidden");
  renderServers();
};
$("#colab-open").onclick = async () => {
  const r = await api(`/api/admin/servers/${srvKind}/colab`, { method: "POST", body: {} }).catch((e) => ({ ok: false, error: e.message }));
  toast(r.ok ? "Đang mở Colab trên trình duyệt — bấm Runtime → Run all" : r.error, r.ok ? "info" : "bad", 5000);
  if (r.url) {
    $("#colab-url").textContent = r.url;
    $("#colab-link").hidden = false;
  }
};
$("#colab-copy").onclick = () => copyText($("#colab-url").textContent);
$("#colab-text").addEventListener("paste", () => setTimeout(() => $("#colab-connect").click(), 50));
$("#colab-connect").onclick = async () => {
  const out = $("#colab-out");
  out.className = "test-out";
  out.textContent = "Đang kiểm tra…";
  $("#colab-connect").disabled = true;
  try {
    const r = await api(`/api/admin/servers/${srvKind}/connect`, { method: "POST", body: { text: $("#colab-text").value } });
    if (!r.ok) throw new Error(r.error);
    out.className = "test-out ok";
    out.textContent = `✓ Đã kết nối ${r.url}${r.model ? ` · ${r.model}` : ""}`;
    INFO = { ...INFO, ...r };
    fillSettings(INFO.config);
    toast(`${SRV_INFO[srvKind].name} dùng Google Colab`);
  } catch (e) {
    out.className = "test-out bad";
    out.textContent = `✗ ${e.message}`;
  } finally {
    $("#colab-connect").disabled = false;
    pollServers();
  }
};
setInterval(() => {
  if (page === "servers" || (SRV && Object.values(SRV.services).some(RUNNING))) pollServers();
}, 1500);
pollServers();
