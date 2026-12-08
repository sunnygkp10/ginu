import { describe, expect, it, vi } from "vitest";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { HEADLESS_LINK, parseAppJson, startVori, type LauncherDeps } from "../src/launcher";
import { LaunchLock, realLockFs } from "../src/lock";
import type { Probe } from "../src/probe";
import { OTHER_LAUNCH_DEADLINE_MS, OWN_LAUNCH_DEADLINE_MS } from "../src/constants";

const VORI: Probe = { kind: "vori", health: { app: "vori", version: "0.1.0", boot: "b", headless: true, local_audio: false } };

/** A fake world: a clock, an engine that comes up `upAfterMs` after it is
 *  launched (or never), and recorders for every side effect. */
function world(opts: {
  running?: boolean; other?: boolean; upAfterMs?: number | null;
  app?: { path: string; version: string } | null; appExists?: boolean;
  launchOk?: boolean; linkOk?: boolean; lock?: "acquired" | "held";
  otherComesUpAt?: number;
} = {}) {
  let now = 0;
  let launchedAt: number | null = opts.running ? 0 : null;
  const calls = { launchApp: [] as string[], links: [] as string[], commands: [] as string[],
                  acquire: 0, release: 0 };
  const up = () => {
    if (opts.running) return true;
    if (opts.otherComesUpAt !== undefined && now >= opts.otherComesUpAt) return true;
    return launchedAt !== null && opts.upAfterMs !== null && opts.upAfterMs !== undefined
      && now >= launchedAt + opts.upAfterMs;
  };
  const deps: LauncherDeps = {
    now: () => now,
    sleep: async (ms) => { now += ms; },
    probe: async () => (opts.other ? { kind: "other" } : up() ? VORI : { kind: "none" }),
    readAppJson: () => (opts.app === undefined ? { path: "/Applications/vori.app", version: "0.1.0" } : opts.app),
    pathExists: () => opts.appExists ?? true,
    launchApp: async (p) => { calls.launchApp.push(p); const ok = opts.launchOk ?? true; if (ok) launchedAt = now; return ok; },
    openDeepLink: async (u) => { calls.links.push(u); const ok = opts.linkOk ?? true; if (ok) launchedAt = now; return ok; },
    runCommand: (c) => { calls.commands.push(c); launchedAt = now; },
    lock: { acquire: () => { calls.acquire++; return opts.lock ?? "acquired"; }, release: () => { calls.release++; } },
  };
  return { deps, calls, clock: () => now };
}

describe("startVori", () => {
  it("attaches to a vori that is already running and launches nothing", async () => {
    const w = world({ running: true });
    const out = await startVori(w.deps, { launchCommand: "" });
    expect(out.kind).toBe("ready");
    expect(w.calls.launchApp).toEqual([]);
    expect(w.calls.links).toEqual([]);
    expect(w.calls.acquire).toBe(0);
  });

  it("reports a port held by something that isn't vori", async () => {
    const w = world({ other: true });
    expect((await startVori(w.deps, { launchCommand: "" })).kind).toBe("portBusy");
    expect(w.calls.launchApp).toEqual([]);
  });

  it("launches the app named in app.json headless, waits for /health, releases the lock", async () => {
    const w = world({ upAfterMs: 12_000 });
    const starting = vi.fn();
    const out = await startVori(w.deps, { launchCommand: "", onStarting: starting });
    expect(out.kind).toBe("ready");
    expect(w.calls.launchApp).toEqual(["/Applications/vori.app"]);
    expect(w.calls.links).toEqual([]);
    expect(starting).toHaveBeenCalledWith("this", OWN_LAUNCH_DEADLINE_MS);
    expect(w.calls.release).toBe(1);
    expect(w.clock()).toBeGreaterThanOrEqual(12_000);
    expect(w.clock()).toBeLessThan(13_000);
  });

  it("falls back to the deep link with no app.json", async () => {
    const w = world({ app: null, upAfterMs: 1_000 });
    expect((await startVori(w.deps, { launchCommand: "" })).kind).toBe("ready");
    expect(w.calls.launchApp).toEqual([]);
    expect(w.calls.links).toEqual([HEADLESS_LINK]);
  });

  it("falls back to the deep link when app.json names a path that's gone", async () => {
    const w = world({ appExists: false, upAfterMs: 1_000 });
    await startVori(w.deps, { launchCommand: "" });
    expect(w.calls.launchApp).toEqual([]);
    expect(w.calls.links).toEqual([HEADLESS_LINK]);
  });

  it("falls back to the deep link when launching the app fails", async () => {
    const w = world({ launchOk: false, upAfterMs: 1_000 });
    expect((await startVori(w.deps, { launchCommand: "" })).kind).toBe("ready");
    expect(w.calls.launchApp.length).toBe(1);
    expect(w.calls.links).toEqual([HEADLESS_LINK]);
  });

  it("says vori isn't installed when nothing handles the deep link, and releases the lock", async () => {
    const w = world({ app: null, linkOk: false });
    expect((await startVori(w.deps, { launchCommand: "" })).kind).toBe("notInstalled");
    expect(w.calls.release).toBe(1);
  });

  it("gives up at the 90 s deadline, not before and not long after", async () => {
    const w = world({ upAfterMs: null });
    const out = await startVori(w.deps, { launchCommand: "" });
    expect(out).toEqual({ kind: "timedOut", by: "this" });
    expect(w.clock()).toBeGreaterThanOrEqual(OWN_LAUNCH_DEADLINE_MS);
    expect(w.clock()).toBeLessThanOrEqual(OWN_LAUNCH_DEADLINE_MS + 500);
    expect(w.calls.release).toBe(1);
  });

  it("waits 60 s on another window's launch and never launches a second time", async () => {
    const w = world({ lock: "held", upAfterMs: null });
    const starting = vi.fn();
    const out = await startVori(w.deps, { launchCommand: "", onStarting: starting });
    expect(out).toEqual({ kind: "timedOut", by: "other" });
    expect(starting).toHaveBeenCalledWith("other", OTHER_LAUNCH_DEADLINE_MS);
    expect(w.clock()).toBeGreaterThanOrEqual(OTHER_LAUNCH_DEADLINE_MS);
    expect(w.clock()).toBeLessThan(OWN_LAUNCH_DEADLINE_MS);
    expect(w.calls.launchApp).toEqual([]);
    expect(w.calls.links).toEqual([]);
    expect(w.calls.release).toBe(0);
  });

  it("attaches when the other window's launch comes up", async () => {
    const w = world({ lock: "held", otherComesUpAt: 20_000 });
    expect((await startVori(w.deps, { launchCommand: "" })).kind).toBe("ready");
    expect(w.calls.launchApp).toEqual([]);
  });

  it("runs vori.launchCommand instead of the app, with no lock", async () => {
    const w = world({ upAfterMs: 3_000 });
    const out = await startVori(w.deps, { launchCommand: "  ~/code/ginu/vm  " });
    expect(out.kind).toBe("ready");
    expect(w.calls.commands).toEqual(["~/code/ginu/vm"]);
    expect(w.calls.launchApp).toEqual([]);
    expect(w.calls.acquire).toBe(0);
  });

  it("reports the port taken if something else answers mid-launch", async () => {
    const w = world({ upAfterMs: null });
    let n = 0;
    const probe = w.deps.probe;
    w.deps.probe = async () => (++n > 3 ? { kind: "other" } : probe());
    expect((await startVori(w.deps, { launchCommand: "" })).kind).toBe("portBusy");
  });

  it("stops waiting when cancelled", async () => {
    const w = world({ upAfterMs: null });
    let cancel = false;
    setTimeout(() => { cancel = true; }, 0);
    const out = await startVori(w.deps, { launchCommand: "", cancelled: () => cancel || w.clock() > 5_000 });
    expect(out.kind).toBe("cancelled");
    expect(w.calls.release).toBe(1);
  });
});

describe("two windows racing", () => {
  it("take the real lock once: one launches, the other waits and attaches", async () => {
    const home = fs.mkdtempSync(path.join(os.tmpdir(), "vori-lock-race-"));
    let now = 0;
    let launchedAt: number | null = null;
    let launches = 0;
    const mk = (owner: string): LauncherDeps => ({
      now: () => now,
      sleep: async (ms) => { await new Promise((r) => setImmediate(r)); now += ms / 2; },
      probe: async () => (launchedAt !== null && now >= launchedAt + 5_000 ? VORI : { kind: "none" }),
      readAppJson: () => ({ path: "/x/vori.app", version: "0.1.0" }),
      pathExists: () => true,
      launchApp: async () => { launches++; launchedAt = now; return true; },
      openDeepLink: async () => false,
      runCommand: () => {},
      lock: new LaunchLock(home, owner, () => now, realLockFs),
    });
    const startedBy: string[] = [];
    const [a, b] = await Promise.all([
      startVori(mk("A"), { launchCommand: "", onStarting: (by) => startedBy.push(by) }),
      startVori(mk("B"), { launchCommand: "", onStarting: (by) => startedBy.push(by) }),
    ]);
    expect(a.kind).toBe("ready");
    expect(b.kind).toBe("ready");
    expect(launches).toBe(1);
    expect(startedBy.sort()).toEqual(["other", "this"]);
    expect(fs.existsSync(path.join(home, "run", "launch.lock"))).toBe(false);
  });
});

describe("parseAppJson", () => {
  it("reads {path, version} and nothing else", () => {
    expect(parseAppJson('{"path":"/Applications/vori.app","version":"0.1.0"}'))
      .toEqual({ path: "/Applications/vori.app", version: "0.1.0" });
    expect(parseAppJson("{}")).toBeNull();
    expect(parseAppJson('{"path":"","version":"1"}')).toBeNull();
    expect(parseAppJson("not json")).toBeNull();
    expect(parseAppJson("null")).toBeNull();
  });
});
