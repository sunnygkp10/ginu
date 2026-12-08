// A stand-in vori for the smoke run: /health, a /ws that answers `have`
// with a hello naming ide_open, and an /ide page that speaks protocol v1
// to the extension, then reports what it heard to /report.
import http from "node:http";
import crypto from "node:crypto";

const port = Number(process.argv[2] || 18766);
let report = null;

const PAGE = `<!doctype html><meta charset="utf-8"><body>fake /ide
<script>
const heard = [];
const post = (m) => window.parent.postMessage(m, "*");
window.addEventListener("message", (ev) => {
  if (ev.source !== window.parent || !ev.data || ev.data.v !== 1) return;
  heard.push(ev.data);
  if (ev.data.type === "hello") {
    post({ v: 1, type: "status", state: "busy", tabs: [{ id: "t1", title: "smoke", state: "busy" }], front: "t1" });
    post({ v: 1, type: "open", path: "src/a.txt", line: 3 });
    post({ v: 1, type: "open", path: "../outside.txt", line: 1 });
    post({ v: 1, type: "exec", cmd: "nope" });
    post({ v: 1, type: "confirmPaths", id: 7, paths: ["src/a.txt", "../outside.txt", "src/missing.txt"] });
  }
  if (ev.data.type === "confirmed") {
    fetch("/report", { method: "POST", body: JSON.stringify({ heard, href: location.href }) });
  }
});
post({ v: 1, type: "ready", acts: ["ide_open"] });
</script>`;

const server = http.createServer((req, res) => {
  const url = new URL(req.url, "http://x");
  if (url.pathname === "/health") {
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify({ app: "vori", version: "smoke", boot: "b", headless: false, local_audio: true }));
  } else if (url.pathname.startsWith("/ide/")) {
    res.setHeader("Content-Type", "text/html");
    res.end(PAGE);
  } else if (url.pathname === "/report" && req.method === "POST") {
    let b = ""; req.on("data", (c) => (b += c)); req.on("end", () => { report = JSON.parse(b); res.end("ok"); });
  } else if (url.pathname === "/report") {
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify(report));
  } else { res.statusCode = 404; res.end(); }
});
server.on("upgrade", (req, sock) => {
  const accept = crypto.createHash("sha1")
    .update(req.headers["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest("base64");
  sock.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`);
  sock.once("data", () => {
    const body = Buffer.from(JSON.stringify({ type: "hello", acts: ["ide_open", "say"] }));
    sock.write(Buffer.concat([Buffer.from([0x81, body.length]), body]));
  });
  sock.on("error", () => {});
});
server.listen(port, "127.0.0.1", () => console.log(`fake vori on ${port}`));
