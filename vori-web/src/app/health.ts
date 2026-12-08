import { useEffect, useState } from 'react';
import { inDesktopShell, tauriCore } from './desktop';

/** The `/health` fields Home's **Turn on voice** banner needs (VS Code
 *  design §2.5, T7) — `local_audio` and `lanes_live`, nothing else. Both
 *  are `undefined` until the first successful poll, and stay that way on
 *  an engine too old to serve `/health` at all: a caller must check
 *  `local_audio === false` explicitly rather than treating `undefined` as
 *  either true or false. */
export interface EngineHealth {
  local_audio: boolean | undefined;
  lanes_live: number | undefined;
}

const HEALTH_POLL_MS = 5000;

/** Polls the local engine's own `/health` via the `engine_health` Tauri
 *  command — never a direct `fetch`. Under the Tauri webview the page's
 *  origin is `tauri://localhost` and the engine sends no
 *  `Access-Control-Allow-Origin` on `/health` (`vori/state/server.py`), so a
 *  cross-origin `fetch` from here is blocked before it ever reaches
 *  `127.0.0.1:8765` — silently, leaving this hook stuck at `undefined`
 *  forever and the banner unable to appear at all. Rust has no such origin
 *  check, so `supervisor::engine_health` (`src-tauri/src/supervisor.rs`)
 *  does the probe against the port the shell's own supervisor owns, and
 *  this hook only asks for the result over IPC.
 *
 *  Desktop-shell only: outside it there is no local engine for this to
 *  mean anything about, and the hook returns `{}` forever rather than
 *  invoking a command nothing on the other end implements. */
export function useEngineHealth(): EngineHealth {
  const [health, setHealth] = useState<EngineHealth>({ local_audio: undefined, lanes_live: undefined });
  useEffect(() => {
    if (!inDesktopShell()) return;
    let live = true;
    const poll = () => {
      tauriCore()
        ?.invoke('engine_health')
        .then((body: unknown) => {
          if (!live || !body || typeof body !== 'object') return;
          const b = body as Record<string, unknown>;
          setHealth({
            local_audio: typeof b.local_audio === 'boolean' ? b.local_audio : undefined,
            lanes_live: typeof b.lanes_live === 'number' ? b.lanes_live : undefined,
          });
        })
        .catch(() => { /* engine restarting, or too old a shell for the command at all */ });
    };
    poll();
    const id = window.setInterval(poll, HEALTH_POLL_MS);
    return () => { live = false; window.clearInterval(id); };
  }, []);
  return health;
}
