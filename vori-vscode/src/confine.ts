// "Refuses anything outside the workspace folders" (design §6.5, §8).
//
// A path from the page is resolved to its real path — symlinks followed, so
// a link inside the folder that points out of it is caught — and accepted
// only when that real path sits inside the real path of a workspace folder.
// A path that doesn't exist is refused too: the page never gets a link to a
// file the host couldn't open.

import * as path from "path";
import { promises as fsp } from "fs";

export interface ConfineFs {
  realpath(p: string): Promise<string>;
  stat(p: string): Promise<{ isFile(): boolean; isDirectory(): boolean }>;
}

const defaultFs: ConfineFs = { realpath: (p) => fsp.realpath(p), stat: (p) => fsp.stat(p) };

function inside(child: string, root: string, caseless: boolean): boolean {
  const c = caseless ? child.toLowerCase() : child;
  const r = caseless ? root.toLowerCase() : root;
  if (c === r) return true;
  const withSep = r.endsWith(path.sep) ? r : r + path.sep;
  return c.startsWith(withSep);
}

/** The real path of `p` if it is an existing file inside one of `roots`,
 *  else null. Relative paths are tried against each root in order. */
export async function confineFile(
  p: string, roots: readonly string[], fs: ConfineFs = defaultFs,
  caseless: boolean = process.platform === "win32" || process.platform === "darwin",
): Promise<string | null> {
  if (!p || p.includes("\0") || roots.length === 0) return null;
  const realRoots: string[] = [];
  for (const r of roots) {
    try { realRoots.push(await fs.realpath(r)); } catch { /* a folder that's gone */ }
  }
  const candidates = path.isAbsolute(p) ? [p] : roots.map((r) => path.join(r, p));
  for (const cand of candidates) {
    let real: string;
    try { real = await fs.realpath(cand); } catch { continue; }
    if (!realRoots.some((r) => inside(real, r, caseless))) continue;
    try {
      if ((await fs.stat(real)).isFile()) return real;
    } catch { /* raced away */ }
  }
  return null;
}
