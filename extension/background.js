// Gọi server ytdub cục bộ thay cho content script: trang youtube.com không được gọi thẳng vào 127.0.0.1
// (Chrome chặn trang web công khai gọi mạng nội bộ), còn service worker của extension có host_permissions thì được.
const BASE = "http://127.0.0.1:8777";

function toBase64(buf) {
  const bytes = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  if (msg.type !== "api") return false;
  fetch(BASE + msg.path)
    .then(async (r) => {
      if (!r.ok) return reply({ ok: false, status: r.status, error: await r.text() });
      if (msg.binary) return reply({ ok: true, b64: toBase64(await r.arrayBuffer()) });
      reply({ ok: true, json: await r.json() });
    })
    .catch((e) => reply({ ok: false, status: 0, error: String(e) }));
  return true; // trả lời bất đồng bộ
});
