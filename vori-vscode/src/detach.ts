// Tell the engine this window is going away (the deactivate hook). The page
// inside the webview also says so when it unloads, but the extension host is
// the one thing that reliably runs when the window closes; the engine's
// heartbeat timeout covers the case where neither does (a killed editor).

import * as http from "http";
import { keyHeader } from "./launchKey";

export const DETACH_TIMEOUT_MS = 1500;

/** POST /ide-detach?win=<id>. Resolves true when the engine answered 2xx;
 *  never rejects and never waits past the timeout (deactivate has seconds). */
export function detachWindow(port: number, win: string, timeoutMs = DETACH_TIMEOUT_MS,
                             launchKey: string | null = null): Promise<boolean> {
  return new Promise((resolve) => {
    let done = false;
    const finish = (ok: boolean) => { if (!done) { done = true; resolve(ok); } };
    try {
      const req = http.request({
        host: "127.0.0.1", port, method: "POST", timeout: timeoutMs,
        path: `/ide-detach?win=${encodeURIComponent(win)}`,
        headers: { "Content-Length": "0", ...keyHeader(launchKey) },
      }, (res) => { res.resume(); finish((res.statusCode ?? 500) < 300); });
      req.on("timeout", () => { req.destroy(); finish(false); });
      req.on("error", () => finish(false));
      req.end();
    } catch {
      finish(false);
    }
  });
}
