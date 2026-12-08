import * as http from "http";
import { afterEach, describe, expect, it } from "vitest";
import { detachWindow } from "../src/detach";

let server: http.Server | null = null;
afterEach(() => new Promise<void>((r) => (server ? server.close(() => r()) : r())));

function serve(handler: http.RequestListener): Promise<number> {
  return new Promise((resolve) => {
    server = http.createServer(handler).listen(0, "127.0.0.1", () => resolve((server!.address() as { port: number }).port));
  });
}

describe("detachWindow", () => {
  it("POSTs the window id to the engine's detach route", async () => {
    const seen: string[] = [];
    const port = await serve((req, res) => { seen.push(`${req.method} ${req.url}`); res.statusCode = 204; res.end(); });
    expect(await detachWindow(port, "sess 1&x")).toBe(true);
    expect(seen).toEqual(["POST /ide-detach?win=sess%201%26x"]);
  });

  it("answers false for a refusal, a dead port or a silent engine, and never throws", async () => {
    const refusing = await serve((_q, res) => { res.statusCode = 403; res.end(); });
    expect(await detachWindow(refusing, "w")).toBe(false);
    await new Promise<void>((r) => server!.close(() => r()));
    expect(await detachWindow(refusing, "w")).toBe(false);
    const silent = await serve(() => {});
    const t0 = Date.now();
    expect(await detachWindow(silent, "w", 150)).toBe(false);
    expect(Date.now() - t0).toBeLessThan(1500);
  });
});
