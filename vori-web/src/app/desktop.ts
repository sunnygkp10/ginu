import { useEffect, useState } from 'react';

/**
 * The desktop shell's event bridge, in one place.
 *
 * The Tauri shell has no socket to the vori session — the supervisor
 * starts the process and watches the port, and that is the whole of their
 * relationship. **The page is the bridge, in both directions**: Rust
 * emits an event the page listens for and turns into an act; the page
 * emits an event Rust listens for and turns into work. Both halves of the
 * updates path (§2.5's check, §4.5's fetch, §5.1's restart) run through
 * exactly that, and so does the tray icon's face.
 *
 * Feature-detected, never assumed: a plain browser tab has no
 * `__TAURI__`, and every caller here must behave sensibly when this
 * returns `undefined` rather than pretending the shell heard it.
 */

export interface TauriEventApi {
  listen: (name: string, cb: (event: { payload?: unknown }) => void) => void;
  emit: (name: string, payload?: unknown) => void;
}

/** The five named commands the gate and the loading screen invoke
 *  (onboarding design §3): `accept_agreement`, `decline_agreement`,
 *  `first_run_state`, `arm_audio`, `restart_session`. No shell-execute
 *  posture is widened by this — it is a typed call to a command Rust
 *  already registered, never a command line the page supplies. */
export interface TauriCoreApi {
  invoke: (cmd: string, args?: Record<string, unknown>) => Promise<unknown>;
}

interface TauriGlobal {
  event?: TauriEventApi;
  core?: TauriCoreApi;
}

/** The shell's event API, or `undefined` in a browser tab. */
export function tauriEvent(): TauriEventApi | undefined {
  return (window as unknown as { __TAURI__?: TauriGlobal }).__TAURI__?.event;
}

/** The shell's command-invoke API, or `undefined` in a browser tab. */
export function tauriCore(): TauriCoreApi | undefined {
  return (window as unknown as { __TAURI__?: TauriGlobal }).__TAURI__?.core;
}

/** Is this page running inside the desktop shell at all? The one question
 *  a surface should ask before offering a control only the shell can
 *  honour — a dead button is worse than an absent one. */
export function inDesktopShell(): boolean {
  return tauriEvent() !== undefined;
}

/** Settings › Engine's Session section (§3.6): whether the running process
 *  is one this shell spawned, or one started from a terminal it does not
 *  own and so cannot restart. Read once from `first_run_state`, kept live
 *  off the same `vori://supervisor` event `Loading.tsx` follows — a
 *  restart flips this the instant the new process reports in. `false` in
 *  a browser tab, where there is no shell to ask. */
export function useAttachedExternal(): boolean {
  const [attached, setAttached] = useState(false);
  useEffect(() => {
    if (!inDesktopShell()) return;
    let live = true;
    const apply = (raw: unknown) => {
      const v = (raw as { attached_external?: boolean } | undefined)?.attached_external;
      if (live && typeof v === 'boolean') setAttached(v);
    };
    tauriCore()?.invoke('first_run_state').then(apply).catch(() => { /* older shell */ });
    tauriEvent()?.listen('vori://supervisor', (event) => apply(event.payload));
    return () => { live = false; };
  }, []);
  return attached;
}

/** The running app's own version, from the shell (`app_version`) — not the
 *  session's `__version__`, which an attached terminal session can leave
 *  behind the app it is attached to. `null` in a browser tab or an older
 *  shell without the command. */
export function useShellVersion(): string | null {
  const [version, setVersion] = useState<string | null>(null);
  useEffect(() => {
    if (!inDesktopShell()) return;
    let live = true;
    tauriCore()?.invoke('app_version')
      .then((v) => { if (live && typeof v === 'string' && v) setVersion(v); })
      .catch(() => { /* older shell */ });
    return () => { live = false; };
  }, []);
  return version;
}

// ── the event names, written once ────────────────────────────────────────

/** Rust → page. Onboarding's "Check for Update…" menu item; the page
 *  answers by dispatching the `update_check` act (§2.5). */
export const CHECK_FOR_UPDATE = 'vori://check-for-update';

/** Page → Rust. A consented fetch (§4.5). The payload is the version, and
 *  it comes from `update_fetch`'s ack rather than from the page's own
 *  reading of the slice — the act is the consent boundary, so the version
 *  it agreed to is the only one that may be acted on. */
export const UPDATE_FETCH = 'vori://update-fetch';

/** Rust → page. The download's outcome, on its way to `update_stage`
 *  (§5.1 steps 1-2). */
export const UPDATE_STAGE = 'vori://update-stage';

/** Page → Rust. **Restart now** on the settings group: stop the session,
 *  install the staged update, relaunch (§5.1 step 3). */
export const UPDATE_RESTART = 'vori://update-restart';

/** Rust → page. The Settings… menu item (§11.1): the window is shown and
 *  focused before this fires, so all the page has to do is navigate. */
export const OPEN_SETTINGS = 'vori://open-settings';

/** Rust → page. A Help menu item (in-app help design §4): the window is
 *  shown first; the payload is a target from `help/menu.ts` HELP_TARGETS. */
export const OPEN_HELP = 'vori://open-help';

/** Page → Rust. The session's own version, for About (§11.3, ON-39). The
 *  shell has no socket to the session — the page is the only party that
 *  ever sees the hello frame's `server.version`, so it tells the shell
 *  once it knows one. */
export const SESSION_VERSION = 'vori://session-version';
