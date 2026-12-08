// `~/.vori/run/launch.lock` (design §2.2): one VS Code window launches vori;
// any other window that wants it while that launch is in flight waits on
// /health instead of launching a second time.
//
// Created with O_EXCL, so two windows racing get exactly one winner. A lock
// older than the launch deadline belongs to a launch that is over (its
// window crashed or closed mid-start), and is taken over.

import * as path from "path";
import * as os from "os";
import * as fs from "fs";
import { LOCK_STALE_MS } from "./constants";

export interface LockFs {
  writeExclusive(p: string, body: string): void;   // throws EEXIST when held
  readFile(p: string): string;
  mtimeMs(p: string): number;                      // throws when absent
  unlink(p: string): void;
  mkdirp(p: string): void;
}

export const realLockFs: LockFs = {
  writeExclusive: (p, body) => fs.writeFileSync(p, body, { flag: "wx", mode: 0o600 }),
  readFile: (p) => fs.readFileSync(p, "utf8"),
  mtimeMs: (p) => fs.statSync(p).mtimeMs,
  unlink: (p) => fs.unlinkSync(p),
  mkdirp: (p) => { fs.mkdirSync(p, { recursive: true }); },
};

/** vori's home, the same rule as the app's `firstrun::home`: `VORI_HOME`,
 *  else `~/.vori`. */
export function voriHome(env: NodeJS.ProcessEnv = process.env): string {
  const over = env.VORI_HOME;
  if (over) return over.startsWith("~") ? path.join(os.homedir(), over.slice(1)) : over;
  return path.join(os.homedir(), ".vori");
}

export type Acquire = "acquired" | "held";

export class LaunchLock {
  readonly file: string;
  constructor(home: string, private owner: string, private now: () => number,
              private fsx: LockFs = realLockFs) {
    this.file = path.join(home, "run", "launch.lock");
  }

  acquire(): Acquire {
    try { this.fsx.mkdirp(path.dirname(this.file)); } catch { /* write will say */ }
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        this.fsx.writeExclusive(this.file, JSON.stringify({ owner: this.owner, at: this.now(), pid: process.pid }));
        return "acquired";
      } catch (e) {
        if ((e as NodeJS.ErrnoException).code !== "EEXIST") {
          // Can't write the lock at all (permissions, read-only home). Launch
          // anyway: the vault lock is the last-line guard against two engines.
          return "acquired";
        }
      }
      let age: number;
      try { age = this.now() - this.fsx.mtimeMs(this.file); } catch { continue; } // vanished: retry
      if (age < LOCK_STALE_MS) return "held";
      try { this.fsx.unlink(this.file); } catch { /* someone else took it over */ }
    }
    return "held";
  }

  /** Removes the lock only if it is still ours. */
  release(): void {
    try {
      const body = JSON.parse(this.fsx.readFile(this.file)) as { owner?: string };
      if (body.owner === this.owner) this.fsx.unlink(this.file);
    } catch { /* absent or unreadable: nothing of ours to remove */ }
  }
}
