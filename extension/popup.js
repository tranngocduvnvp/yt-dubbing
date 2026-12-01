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
  for (const k of ["duck", "voice"]) {
    $(k).value = cfg[k];
    $(k).addEventListener("input", () => chrome.storage.sync.set({ [k]: Number($(k).value) }));
  }
});

// bật / tắt thuyết minh cho video ở tab đang mở
function showVideo(r) {
  const b = $("toggle");
  if (!r || !r.vid) {
    b.disabled = true;
    b.textContent = "Mở một video YouTube để thuyết minh";
    $("video").textContent = "";
    return;
  }
  b.disabled = false;
  b.classList.toggle("on", r.on);
  b.textContent = r.on ? "■ Tắt thuyết minh video này" : "▶ Thuyết minh video này";
  $("video").textContent = r.on ? "Đang thuyết minh · lần sau mở lại video này sẽ tự chạy" : "Video này đang xem bản gốc";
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

chrome.runtime.sendMessage({ type: "api", path: "/api/health" }, (r) => {
  const s = $("status");
  if (r && r.ok) s.textContent = `✅ Server ytdub đang chạy · giọng ${r.json.tts === "omnivoice" ? "OmniVoice" : "edge-tts"}`;
  else s.innerHTML = "⚠️ Chưa thấy server — mở terminal trong thư mục ytdub, chạy <code>.venv/bin/ytdub serve</code>";
});
