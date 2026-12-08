import { afterEach, describe, expect, it } from "vitest";
import * as http from "http";
import * as crypto from "crypto";
import type { AddressInfo } from "net";
import { classifyHealth, encodeFrame, FrameReader, probeHealth, readHelloActs } from "../src/probe";

const servers: http.Server[] = [];
const sockets = new Set<import("net").Socket>();
afterEach(async () => {
  // Upgraded sockets leave the server's own bookkeeping; end them by hand.
  for (const s of sockets) s.destroy();
  sockets.clear();
  await Promise.all(servers.splice(0).map((s) => new Promise((r) => { s.closeAllConnections?.(); s.close(r); })));
});

function listen(handler: http.RequestListener): Promise<number> {
  const s = http.createServer(handler);
  servers.push(s);
  return new Promise((r) => s.listen(0, "127.0.0.1", () => r((s.address() as AddressInfo).port)));
}

const HEALTH = JSON.stringify({ app: "vori", version: "0.1.0", boot: "abc", pid: 1, headless: true,
  local_audio: false, clients: {}, lanes_live: 0, ide: {}, dreamer_pending: false });

describe("classifyHealth", () => {
  it("knows vori by app == 'vori', and nothing else", () => {
    const p = classifyHealth(200, HEALTH);
    expect(p).toEqual({ kind: "vori", health: { app: "vori", version: "0.1.0", boot: "abc", headless: true, local_audio: false } });
    expect(classifyHealth(200, '{"app":"other"}').kind).toBe("other");
    expect(classifyHealth(200, "<html>").kind).toBe("other");
    expect(classifyHealth(404, HEALTH).kind).toBe("other");
    expect(classifyHealth(200, "null").kind).toBe("other");
  });
});

describe("probeHealth", () => {
  it("finds vori", async () => {
    const port = await listen((req, res) => {
      expect(req.url).toBe("/health");
      res.setHeader("Content-Type", "application/json");
      res.end(HEALTH);
    });
    expect((await probeHealth(port)).kind).toBe("vori");
  });

  it("calls any other answer on the port 'other' (design §9: port in use)", async () => {
    const port = await listen((_, res) => res.end("<html>a dev server</html>"));
    expect((await probeHealth(port)).kind).toBe("other");
  });

  it("calls nothing listening 'none'", async () => {
    const port = await listen(() => {});
    await new Promise((r) => { const s = servers.pop()!; s.close(r); });
    expect((await probeHealth(port)).kind).toBe("none");
  });

  it("gives up on a server that never answers within the deadline", async () => {
    const port = await listen(() => { /* hangs */ });
    const t0 = Date.now();
    expect((await probeHealth(port, 150)).kind).toBe("none");
    expect(Date.now() - t0).toBeLessThan(1_500);
  });
});

/** A fake state server /ws: checks the handshake and the masked `have`,
 *  then sends `frames` raw. */
function wsServer(frames: (have: unknown) => Buffer[], opts: { refuse?: boolean } = {}): Promise<number> {
  const s = http.createServer((_, res) => { res.statusCode = 403; res.end(); });
  servers.push(s);
  s.on("upgrade", (req, sock) => {
    sockets.add(sock as import("net").Socket);
    if (opts.refuse) { sock.end("HTTP/1.1 403 Forbidden\r\n\r\n"); return; }
    expect(req.headers.origin).toBeUndefined();
    const accept = crypto.createHash("sha1")
      .update(String(req.headers["sec-websocket-key"]) + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest("base64");
    sock.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`);
    // Client frames are masked; FrameReader unmasks them.
    const r = new FrameReader((t) => { for (const f of frames(JSON.parse(t))) sock.write(f); }, () => {});
    sock.on("data", (d: Buffer) => {
      if ((d[1] & 0x80) === 0 && d[0] !== 0x88) throw new Error("client frame not masked");
      r.push(d);
    });
    sock.on("error", () => {});
  });
  return new Promise((res) => s.listen(0, "127.0.0.1", () => res((s.address() as AddressInfo).port)));
}

/** Server frames: unmasked, optionally split into a text frame plus
 *  continuations. */
function serverFrames(text: string, pieces = 1): Buffer[] {
  const body = Buffer.from(text);
  const size = Math.ceil(body.length / pieces);
  const out: Buffer[] = [];
  for (let i = 0; i < pieces; i++) {
    const part = body.subarray(i * size, (i + 1) * size);
    const fin = i === pieces - 1 ? 0x80 : 0;
    const op = i === 0 ? 0x1 : 0x0;
    let head: Buffer;
    if (part.length < 126) head = Buffer.from([fin | op, part.length]);
    else if (part.length < 65536) { head = Buffer.alloc(4); head[0] = fin | op; head[1] = 126; head.writeUInt16BE(part.length, 2); }
    else { head = Buffer.alloc(10); head[0] = fin | op; head[1] = 127; head.writeBigUInt64BE(BigInt(part.length), 2); }
    out.push(Buffer.concat([head, part]));
  }
  return out;
}

describe("readHelloActs", () => {
  it("sends `have` and reads acts from the hello, skipping what comes first", async () => {
    let got: unknown = null;
    const port = await wsServer((have) => {
      got = have;
      return [...serverFrames('{"type":"caps","acts":["nope"]}'),
              ...serverFrames(JSON.stringify({ type: "hello", root: {}, state: { big: "x".repeat(70_000) },
                                               acts: ["ide_open", "say"] }), 3)];
    });
    expect(await readHelloActs(port)).toEqual(["ide_open", "say"]);
    expect(got).toEqual({ type: "have", versions: {} });
  });

  it("returns the acts of an engine too old for the extension, so the caller can say so", async () => {
    const port = await wsServer(() => serverFrames(JSON.stringify({ type: "hello", acts: ["say"] })));
    expect(await readHelloActs(port)).toEqual(["say"]);
  });

  it("is null when the upgrade is refused or nothing answers in time", async () => {
    const refused = await wsServer(() => [], { refuse: true });
    expect(await readHelloActs(refused, 1_000)).toBeNull();
    const silent = await wsServer(() => []);
    const t0 = Date.now();
    expect(await readHelloActs(silent, 200)).toBeNull();
    expect(Date.now() - t0).toBeLessThan(1_500);
  });
});

describe("FrameReader", () => {
  it("reassembles a message split byte by byte", () => {
    const got: string[] = [];
    const r = new FrameReader((t) => got.push(t), () => { throw new Error("failed"); });
    const bytes = Buffer.concat(serverFrames("héllo ".repeat(40), 2));
    for (const b of bytes) r.push(Buffer.from([b]));
    expect(got).toEqual(["héllo ".repeat(40)]);
  });

  it("round-trips its own masked frames", () => {
    const got: string[] = [];
    const r = new FrameReader((t) => got.push(t), () => {});
    r.push(encodeFrame(0x1, Buffer.from("x".repeat(70_000))));
    expect(got[0].length).toBe(70_000);
  });

  it("gives up on a message past its size cap", () => {
    let failed = false;
    const r = new FrameReader(() => {}, () => { failed = true; }, 100);
    r.push(Buffer.concat(serverFrames("x".repeat(200))));
    expect(failed).toBe(true);
  });
});
