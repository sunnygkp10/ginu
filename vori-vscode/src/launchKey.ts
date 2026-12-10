// The engine's key for this launch (vori/state/launch_key.py): every private
// route wants it. Read afresh each time, because a restart changes it.

import * as fs from "fs";
import * as path from "path";
import { voriHome } from "./lock";

/** The key, or null when there is no engine or one too old to ask for it. */
export function readLaunchKey(home: string = voriHome()): string | null {
  try {
    const key = fs.readFileSync(path.join(home, "run", "launch-key"), "utf8").trim();
    return /^[\w-]+$/.test(key) ? key : null;
  } catch {
    return null;
  }
}

/** It as a request header. */
export function keyHeader(key: string | null): Record<string, string> {
  return key ? { "X-Vori-Key": key } : {};
}
