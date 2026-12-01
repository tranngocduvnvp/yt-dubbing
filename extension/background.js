// Gọi server ytdub thay cho content script: trang youtube.com không được gọi thẳng vào 127.0.0.1 / server khác
// (Chrome chặn trang công khai gọi mạng nội bộ, CORS), còn service worker của extension có host permission thì được.
// Địa chỉ server + token đặt trong popup (chrome.storage.local); mặc định server trên chính máy này.
const DEFAULT_SERVER = "http://127.0.0.1:8777";

function toBase64(buf) {
  const bytes = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

async function serverConf() {
  const { server, token } = await chrome.storage.local.get({ server: DEFAULT_SERVER, token: "" });
  return { base: (server || DEFAULT_SERVER).replace(/\/+$/, ""), token };
}

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  if (msg.type !== "api") return false;
  (async () => {
    const { base, token } = await serverConf();
    const headers = {};
    if (token) headers.Authorization = `Bearer ${token}`;
    if (msg.body !== undefined) headers["Content-Type"] = "application/json";
    const r = await fetch(base + msg.path, {
      method: msg.body !== undefined ? "POST" : "GET",
      headers,
      body: msg.body !== undefined ? JSON.stringify(msg.body) : undefined,
    });
    if (!r.ok) return reply({ ok: false, status: r.status, error: await r.text() });
    if (msg.binary) return reply({ ok: true, b64: toBase64(await r.arrayBuffer()) });
    reply({ ok: true, json: await r.json() });
  })().catch((e) => reply({ ok: false, status: 0, error: String(e) }));
  return true; // trả lời bất đồng bộ
});
