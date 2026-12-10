// Finding vori: GET /health (design §2.5), then — only for an engine that
// answered as vori — one look at `hello.acts` over /ws to tell an engine
// too old for this extension (no `ide_open`, design §6.2) from one that can
// serve it. Both are bounded by a deadline and neither ever throws.

import * as http from "http";
import * as crypto from "crypto";
import { HEALTH_TIMEOUT_MS, HELLO_TIMEOUT_MS } from "./constants";
import { keyHeader } from "./launchKey";

export interface Health {
  app: "vori";
  version: string;
  boot: string;
  headless: boolean;
  local_audio: boolean;
}

export type Probe =
  | { kind: "vori"; health: Health }
  /** Something answered on the port, and it isn't vori (design §9). */
  | { kind: "other" }
  /** Nothing listening, or nothing in time. */
  | { kind: "none" };

/** Pure: what a /health answer means. */
export function classifyHealth(status: number, body: string): Probe {
  if (status !== 200) return { kind: "other" };
  let j: unknown;
  try { j = JSON.parse(body); } catch { return { kind: "other" }; }
  if (typeof j !== "object" || j === null) return { kind: "other" };
  const o = j as Record<string, unknown>;
  if (o.app !== "vori") return { kind: "other" };
  return {
    kind: "vori",
    health: {
      app: "vori",
      version: typeof o.version === "string" ? o.version : "",
      boot: typeof o.boot === "string" ? o.boot : "",
      headless: o.headless === true,
      local_audio: o.local_audio !== false,
    },
  };
}

export function probeHealth(port: number, timeoutMs = HEALTH_TIMEOUT_MS): Promise<Probe> {
  return new Promise((resolve) => {
    let settled = false;
    const done = (p: Probe) => { if (!settled) { settled = true; resolve(p); } };
    const req = http.get({ host: "127.0.0.1", port, path: "/health", timeout: timeoutMs }, (res) => {
      const chunks: Buffer[] = [];
      let size = 0;
      res.on("data", (c: Buffer) => {
        size += c.length;
        // /health is a few hundred bytes; anything huge isn't vori.
        if (size > 64 * 1024) { req.destroy(); done({ kind: "other" }); return; }
        chunks.push(c);
      });
      res.on("end", () => done(classifyHealth(res.statusCode ?? 0, Buffer.concat(chunks).toString("utf8"))));
      res.on("error", () => done({ kind: "none" }));
    });
    req.on("timeout", () => { req.destroy(); done({ kind: "none" }); });
    req.on("error", () => done({ kind: "none" }));
  });
}

// ---------------------------------------------------------------------------
// hello.acts over /ws — a minimal RFC 6455 client: one upgrade, one masked
// `have`, read frames until the `hello`, close. No Origin header: the state
// server admits local non-browser processes without one (design §8).
// ---------------------------------------------------------------------------

/** `acts` from the engine's hello, or null if it couldn't be read in time
 *  (the caller then degrades to trying the page, rather than refusing). */
export function readHelloActs(port: number, timeoutMs = HELLO_TIMEOUT_MS,
                              launchKey: string | null = null): Promise<string[] | null> {
  return new Promise((resolve) => {
    let settled = false;
    let sock: import("net").Socket | null = null;
    const finish = (v: string[] | null) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (sock) {
        // A close frame (masked, empty) and then the socket.
        try { sock.end(encodeFrame(0x8, Buffer.alloc(0))); } catch { /* gone */ }
        setTimeout(() => sock?.destroy(), 200).unref?.();
      }
      resolve(v);
    };
    const timer = setTimeout(() => { req.destroy(); finish(null); }, timeoutMs);
    const key = crypto.randomBytes(16).toString("base64");
    const req = http.request({
      host: "127.0.0.1", port, path: "/ws",
      headers: { Connection: "Upgrade", Upgrade: "websocket",
                 "Sec-WebSocket-Version": "13", "Sec-WebSocket-Key": key, ...keyHeader(launchKey) },
    });
    req.on("error", () => finish(null));
    req.on("response", () => finish(null)); // no upgrade: refused, or not a vori
    req.on("upgrade", (res, s, head) => {
      sock = s;
      const expect = crypto.createHash("sha1")
        .update(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest("base64");
      if (res.headers["sec-websocket-accept"] !== expect) { finish(null); return; }
      const reader = new FrameReader((text) => {
        let m: unknown;
        try { m = JSON.parse(text); } catch { return; }
        if (typeof m !== "object" || m === null) return;
        const o = m as Record<string, unknown>;
        if (o.type !== "hello") return;
        const acts = Array.isArray(o.acts) ? o.acts.filter((a): a is string => typeof a === "string") : [];
        finish(acts);
      }, () => finish(null));
      s.on("data", (d: Buffer) => reader.push(d));
      s.on("error", () => finish(null));
      s.on("close", () => finish(null));
      if (head && head.length) reader.push(head);
      s.write(encodeFrame(0x1, Buffer.from(JSON.stringify({ type: "have", versions: {} }))));
    });
    req.end();
  });
}

/** One client frame: FIN set, masked, as RFC 6455 requires of clients. */
export function encodeFrame(opcode: number, payload: Buffer): Buffer {
  const mask = crypto.randomBytes(4);
  const len = payload.length;
  let header: Buffer;
  if (len < 126) {
    header = Buffer.from([0x80 | opcode, 0x80 | len]);
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x80 | opcode; header[1] = 0x80 | 126; header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x80 | opcode; header[1] = 0x80 | 127; header.writeBigUInt64BE(BigInt(len), 2);
  }
  const body = Buffer.alloc(len);
  for (let i = 0; i < len; i++) body[i] = payload[i] ^ mask[i % 4];
  return Buffer.concat([header, mask, body]);
}

/** Reassembles server frames (unmasked, possibly fragmented, possibly split
 *  across reads) into text messages. Gives up past `maxMessage` bytes: a
 *  hello is a few KB, and this is a probe, not a client. */
export class FrameReader {
  private buf = Buffer.alloc(0);
  private parts: Buffer[] = [];
  private partsLen = 0;
  private dead = false;
  constructor(private onText: (t: string) => void, private onFail: () => void,
              private maxMessage = 8 * 1024 * 1024) {}

  push(d: Buffer): void {
    if (this.dead) return;
    this.buf = Buffer.concat([this.buf, d]);
    for (;;) {
      if (this.buf.length < 2) return;
      const b0 = this.buf[0], b1 = this.buf[1];
      const fin = (b0 & 0x80) !== 0, op = b0 & 0x0f, masked = (b1 & 0x80) !== 0;
      let len = b1 & 0x7f, off = 2;
      if (len === 126) {
        if (this.buf.length < 4) return;
        len = this.buf.readUInt16BE(2); off = 4;
      } else if (len === 127) {
        if (this.buf.length < 10) return;
        const big = this.buf.readBigUInt64BE(2);
        if (big > BigInt(this.maxMessage)) { this.fail(); return; }
        len = Number(big); off = 10;
      }
      if (masked) off += 4;
      if (this.buf.length < off + len) return;
      let payload = this.buf.subarray(off, off + len);
      if (masked) {
        const m = this.buf.subarray(off - 4, off);
        payload = Buffer.from(payload.map((x, i) => x ^ m[i % 4]));
      }
      this.buf = this.buf.subarray(off + len);
      if (op === 0x8) { this.fail(); return; }       // close
      if (op === 0x9 || op === 0xa) continue;          // ping/pong: ignored
      if (op !== 0x1 && op !== 0x0 && op !== 0x2) { this.fail(); return; }
      this.partsLen += payload.length;
      if (this.partsLen > this.maxMessage) { this.fail(); return; }
      this.parts.push(Buffer.from(payload));
      if (fin) {
        const msg = Buffer.concat(this.parts);
        this.parts = []; this.partsLen = 0;
        this.onText(msg.toString("utf8"));
        if (this.dead) return;
      }
    }
  }

  private fail(): void { this.dead = true; this.onFail(); }
}
