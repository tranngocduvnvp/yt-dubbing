const DEFAULTS = { subMode: "both", duck: 0.25, voice: 1.0, rate: 1.0 };
const RATE_MIN = 0.75;
const RATE_MAX = 1.5;
const RATE_STEP = 0.05;
const $ = (id) => document.getElementById(id);

chrome.storage.sync.get(DEFAULTS, (cfg) => {
  // phụ đề
  for (const r of document.querySelectorAll("input[name=sub]")) {
    r.checked = r.value === cfg.subMode;
    r.addEventListener("change", () => chrome.storage.sync.set({ subMode: r.value }));
  }
  // tốc độ
  let rate = cfg.rate;
  const showRate = () => {
    $("rateVal").textContent = `${rate.toFixed(2)}×`;
    $("rateDown").disabled = rate <= RATE_MIN + 1e-9;
    $("rateUp").disabled = rate >= RATE_MAX - 1e-9;
  };
  const setRate = (r) => {
    rate = Math.round(Math.min(RATE_MAX, Math.max(RATE_MIN, r)) * 100) / 100;
    showRate();
    chrome.storage.sync.set({ rate });
  };
  $("rateDown").onclick = () => setRate(rate - RATE_STEP);
  $("rateUp").onclick = () => setRate(rate + RATE_STEP);
  $("rateReset").onclick = () => setRate(1.0);
  showRate();
  // âm lượng
  const showVol = (k) => {
    const v = Number($(k).value);
    $(`${k}Out`).textContent = v ? `${Math.round(v * 100)}%` : "tắt";
    $(k).style.setProperty("--p", `${(v / Number($(k).max)) * 100}%`);
  };
  for (const k of ["duck", "voice"]) {
    $(k).value = cfg[k];
    showVol(k);
    $(k).addEventListener("input", () => {
      showVol(k);
      chrome.storage.sync.set({ [k]: Number($(k).value) });
    });
  }
});

// bật / tắt thuyết minh cho video ở tab đang mở
function showVideo(r) {
  const b = $("toggle");
  if (!r || !r.vid) {
    b.disabled = true;
    b.textContent = "Mở một video YouTube để thuyết minh";
    $("video").textContent = "";
    $("video").className = "";
    return;
  }
  b.disabled = false;
  b.classList.toggle("on", r.on);
  b.textContent = r.on ? "■  Tắt thuyết minh video này" : "▶  Thuyết minh video này";
  $("video").className = r.on ? "on" : "";
  $("video").textContent = r.on
    ? "Đang thuyết minh · lần sau mở lại video này sẽ tự chạy"
    : "Video này đang xem bản gốc";
}
chrome.tabs.query({ active: true, currentWindow: true }, ([tab]) => {
  if (!tab) return showVideo(null);
  chrome.tabs.sendMessage(tab.id, { type: "get" }, (r) => {
    if (chrome.runtime.lastError) return showVideo(null); // không phải trang YouTube (hoặc trang mở trước khi cài)
    showVideo(r);
    $("toggle").onclick = () =>
      chrome.tabs.sendMessage(tab.id, { type: "set", on: !r.on }, (r2) => {
        if (!chrome.runtime.lastError) showVideo((r = r2));
      });
  });
});

let warn = "";
function checkServer() {
  chrome.runtime.sendMessage({ type: "api", path: "/api/health" }, (r) => {
    const s = $("status");
    const mark = (k) => { s.className = k; $("dot").className = `dot ${k}`; };
    if (r && r.ok) {
      mark(warn ? "warn" : "ok");
      s.textContent = `Server đang chạy · giọng ${r.json.tts === "omnivoice" ? "OmniVoice" : "edge-tts"}${warn}`;
      loadUsage();
      return;
    }
    $("srv").open = true;
    $("usage").textContent = "—";
    mark("bad");
    if (r && r.status === 401) s.textContent = "Server từ chối: sai token. Dán đúng YTDUB_TOKEN của server.";
    else s.innerHTML = "Chưa thấy server. Mở ứng dụng <b>ytdub</b> trên máy này, hoặc nhập địa chỉ VPS bên dưới.";
  });
}

// địa chỉ server + token (lưu ở máy, không đồng bộ qua tài khoản Google)
const DEFAULT_SERVER = "http://127.0.0.1:8777";
chrome.storage.local.get({ server: DEFAULT_SERVER, token: "" }, (c) => {
  $("server").value = c.server;
  $("token").value = c.token;
});
$("save").onclick = async () => {
  let server = $("server").value.trim().replace(/\/+$/, "") || DEFAULT_SERVER;
  if (!/^https?:\/\//.test(server)) server = `https://${server}`;
  let origin;
  try {
    origin = new URL(server).origin;
  } catch {
    $("status").textContent = "Địa chỉ server không hợp lệ";
    return;
  }
  // server khác 127.0.0.1:8777 → xin quyền gọi tới địa chỉ đó (Chrome hỏi một lần)
  if (origin !== DEFAULT_SERVER && !(await chrome.permissions.request({ origins: [`${origin}/*`] }))) {
    $("status").textContent = "Cần cho phép extension gọi tới server này";
    return;
  }
  warn =
    origin.startsWith("http://") && !/^http:\/\/(127\.0\.0\.1|localhost)(:|$)/.test(origin)
      ? " · nên dùng https:// (token qua http không được mã hoá)"
      : "";
  await chrome.storage.local.set({ server, token: $("token").value.trim() });
  $("server").value = server;
  $("status").textContent = "Đang kiểm tra server…";
  checkServer();
};
checkServer();

// thống kê token + tiền API dịch (server cộng từ .cache/usage.jsonl)
const fmtTok = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 1e4 ? `${Math.round(n / 1e3)}k` : String(n));
const fmtUsd = (x) => `$${x > 0 && x < 0.01 ? x.toFixed(4) : x.toFixed(2)}`;
const fmtVnd = (x, rate) => `${Math.round(x * rate).toLocaleString("vi-VN")} đ`;
function loadUsage() {
  chrome.runtime.sendMessage({ type: "api", path: "/api/usage?days=7" }, (r) => {
    const box = $("usage");
    if (!r || !r.ok) {
      box.textContent =
        r && r.status === 404 ? "Server bản cũ — tắt rồi chạy lại ytdub serve để xem thống kê." : "Chưa thấy server.";
      return;
    }
    const u = r.json;
    const card = (title, d) =>
      `<div class="stat"><small>${title}</small><b>${fmtUsd(d.usd)}</b>` +
      `<small>≈ ${fmtVnd(d.usd, u.usd_vnd)} · ${fmtTok(d.tokens_in + d.tokens_out)} token</small></div>`;
    const rows = u.days
      .map((d) => {
        const [, m, dd] = d.day.split("-");
        const zero = d.tokens_in + d.tokens_out === 0 && d.cache_hits === 0;
        return (
          `<tr class="${zero ? "zero" : ""}"><td>${dd}/${m}</td><td>${fmtTok(d.tokens_in)}</td>` +
          `<td>${fmtTok(d.tokens_out)}</td><td>${d.calls}</td><td>${d.cache_hits}</td><td>${fmtUsd(d.usd)}</td></tr>`
        );
      })
      .join("");
    const since = u.since ? u.since.split("-").slice(1).reverse().join("/") : "";
    box.className = "";
    box.innerHTML =
      `<div class="cards">${card("Hôm nay", u.days[0])}${card(since ? `Từ ${since} tới nay` : "Tới nay", u.total)}</div>` +
      `<details><summary>Token 7 ngày gần nhất</summary>` +
      `<table><tr><th>Ngày</th><th>Vào</th><th>Ra</th><th>Lượt</th><th>Cache</th><th>Tiền</th></tr>${rows}</table>` +
      `<div class="hint">${u.model} · $${u.price_in} / $${u.price_out} mỗi 1M token vào / ra. ` +
      `Cache = câu đã dịch được dùng lại, không tốn tiền.</div></details>`;
  });
}
