// Gọi server ytdub thay cho content script: trang youtube.com không được gọi thẳng vào 127.0.0.1 / server khác
// (Chrome chặn trang công khai gọi mạng nội bộ, CORS), còn service worker của extension có host permission thì được.
// Địa chỉ server + token đặt trong popup (chrome.storage.local); mặc định server trên chính máy này.
const DEFAULT_SERVER = "http://127.0.0.1:8777";
const MAX_VIDS = 500; // số video nhớ trạng thái "đã bật thuyết minh"

// storage.local chứa token → chỉ popup + service worker (tiến trình riêng của extension) đọc được; content script
// chạy chung tiến trình với tab youtube.com nên không được chạm vào (lỡ tab bị khai thác lỗi Chrome cũng không lộ token).
// Mức truy cập không được Chrome lưu lại → đặt mỗi lần service worker khởi động; onStartup để nó chạy ngay khi mở Chrome.
const lockStorage = () => chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" }).catch(() => {});
lockStorage();
chrome.runtime.onStartup.addListener(lockStorage);
chrome.runtime.onInstalled.addListener(lockStorage);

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

// danh sách video đã bật thuyết minh (content script không đọc thẳng storage.local được nữa → hỏi qua đây)
async function getVid(vid) {
  const { dubVids } = await chrome.storage.local.get({ dubVids: {} });
  return !!dubVids[vid];
}
async function setVid(vid, on, fromTab) {
  const { dubVids } = await chrome.storage.local.get({ dubVids: {} });
  if (on) dubVids[vid] = Date.now();
  else delete dubVids[vid];
  const keys = Object.keys(dubVids);
  if (keys.length > MAX_VIDS) {
    keys.sort((a, b) => dubVids[a] - dubVids[b]);
    for (const k of keys.slice(0, keys.length - MAX_VIDS)) delete dubVids[k];
  }
  await chrome.storage.local.set({ dubVids });
  // báo các tab khác đang mở cùng video để bật / tắt theo
  for (const t of await chrome.tabs.query({})) {
    if (t.id !== fromTab) chrome.tabs.sendMessage(t.id, { type: "vid-changed", vid, on }).catch(() => {});
  }
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg.type === "vid-get") {
    getVid(msg.vid).then(reply, () => reply(false));
    return true;
  }
  if (msg.type === "vid-set") {
    setVid(msg.vid, msg.on, sender.tab?.id).then(() => reply(true), () => reply(false));
    return true;
  }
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
