import { describe, expect, it } from "vitest";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { LaunchLock, voriHome, type LockFs } from "../src/lock";
import { LOCK_STALE_MS } from "../src/constants";

const tmpHome = () => fs.mkdtempSync(path.join(os.tmpdir(), "vori-lock-"));

describe("LaunchLock", () => {
  it("is taken once: the second window sees it held", () => {
    const home = tmpHome();
    const a = new LaunchLock(home, "A", () => Date.now());
    const b = new LaunchLock(home, "B", () => Date.now());
    expect(a.acquire()).toBe("acquired");
    expect(b.acquire()).toBe("held");
    a.release();
    expect(b.acquire()).toBe("acquired");
  });

  it("only its owner removes it", () => {
    const home = tmpHome();
    const a = new LaunchLock(home, "A", () => Date.now());
    const b = new LaunchLock(home, "B", () => Date.now());
    a.acquire();
    b.release();
    expect(fs.existsSync(a.file)).toBe(true);
    a.release();
    expect(fs.existsSync(a.file)).toBe(false);
  });

  it("takes over a lock older than the launch deadline", () => {
    const home = tmpHome();
    new LaunchLock(home, "crashed", () => Date.now()).acquire();
    const later = Date.now() + LOCK_STALE_MS + 1_000;
    const b = new LaunchLock(home, "B", () => later);
    expect(b.acquire()).toBe("acquired");
    expect(JSON.parse(fs.readFileSync(b.file, "utf8")).owner).toBe("B");
  });

  it("does not take over a fresh one", () => {
    const home = tmpHome();
    new LaunchLock(home, "A", () => Date.now()).acquire();
    const soon = Date.now() + LOCK_STALE_MS - 5_000;
    expect(new LaunchLock(home, "B", () => soon).acquire()).toBe("held");
  });

  it("launches anyway when the lock can't be written at all (the vault lock still guards)", () => {
    const fsx: LockFs = {
      writeExclusive: () => { const e = new Error("EACCES") as NodeJS.ErrnoException; e.code = "EACCES"; throw e; },
      readFile: () => { throw new Error("no"); },
      mtimeMs: () => { throw new Error("no"); },
      unlink: () => {},
      mkdirp: () => {},
    };
    expect(new LaunchLock("/nowhere", "A", () => 0, fsx).acquire()).toBe("acquired");
  });
});

describe("voriHome", () => {
  it("follows VORI_HOME, then ~/.vori — the app's rule", () => {
    expect(voriHome({ VORI_HOME: "/tmp/vh" })).toBe("/tmp/vh");
    expect(voriHome({ VORI_HOME: "~/vh" })).toBe(path.join(os.homedir(), "vh"));
    expect(voriHome({})).toBe(path.join(os.homedir(), ".vori"));
  });
});
