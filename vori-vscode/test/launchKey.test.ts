import * as fs from "fs";
import * as http from "http";
import * as os from "os";
import * as path from "path";
import type { AddressInfo } from "net";
import { afterEach, describe, expect, it } from "vitest";
import { detachWindow } from "../src/detach";
import { readLaunchKey } from "../src/launchKey";
import { readHelloActs } from "../src/probe";

const servers: http.Server[] = [];
afterEach(() => { for (const s of servers.splice(0)) { s.closeAllConnections(); s.close(); } });

function listen(seen: (string | undefined)[]): Promise<number> {
  const s = http.createServer((req, res) => {
    seen.push(req.headers["x-vori-key"] as string | undefined);
    res.statusCode = 204;
    res.end();
  });
  s.on("upgrade", (req, sock) => { seen.push(req.headers["x-vori-key"] as string | undefined); sock.destroy(); });
  servers.push(s);
  return new Promise((r) => s.listen(0, "127.0.0.1", () => r((s.address() as AddressInfo).port)));
}

describe("the launch key", () => {
  it("is read from the engine's file", () => {
    const home = fs.mkdtempSync(path.join(os.tmpdir(), "vori-key-"));
    expect(readLaunchKey(home)).toBeNull();
    fs.mkdirSync(path.join(home, "run"));
    fs.writeFileSync(path.join(home, "run", "launch-key"), "Ab-9_z");
    expect(readLaunchKey(home)).toBe("Ab-9_z");
    fs.writeFileSync(path.join(home, "run", "launch-key"), "<html>");
    expect(readLaunchKey(home)).toBeNull();
  });

  it("goes on the two requests that need it", async () => {
    const seen: (string | undefined)[] = [];
    const port = await listen(seen);
    expect(await detachWindow(port, "w", undefined, "K")).toBe(true);
    await readHelloActs(port, 500, "K");
    await detachWindow(port, "w");
    expect(seen).toEqual(["K", "K", undefined]);
  });
});
