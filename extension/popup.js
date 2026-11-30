const DEFAULTS = { enabled: true, subs: true, duck: 0.25, voice: 1.0 };
chrome.storage.sync.get(DEFAULTS, (cfg) => {
  for (const [k, v] of Object.entries(cfg)) {
    const el = document.getElementById(k);
    if (el.type === "checkbox") el.checked = v;
    else el.value = v;
    el.addEventListener("input", () =>
      chrome.storage.sync.set({ [k]: el.type === "checkbox" ? el.checked : Number(el.value) }),
    );
  }
});
chrome.runtime.sendMessage({ type: "api", path: "/api/health" }, (r) => {
  const s = document.getElementById("status");
  if (r && r.ok) s.textContent = `✅ Server ytdub đang chạy · giọng ${r.json.tts === "omnivoice" ? "OmniVoice" : "edge-tts"}`;
  else s.innerHTML = "⚠️ Chưa thấy server — mở terminal trong thư mục ytdub, chạy <code>.venv/bin/ytdub serve</code>";
});
