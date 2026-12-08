// Starting vori from VS Code (design §2.2, §6.3). Pure over its deps, so
// every outcome and deadline is tested with a fake clock, fs and process.
//
// The order, from the design:
//   1. Something already answers /health as vori: attach. Never launch.
//   2. `vori.launchCommand` is set (a source checkout's `vm`): run it.
//   3. Another window holds the launch lock: wait for it (60 s).
//   4. `run/app.json` names an installed app: launch it `--headless`.
//   5. Else the deep link `vori://start?headless=1`.
//   6. Else vori isn't installed.
// Then wait for /health (90 s). It never waits without a deadline.

import type { Probe } from "./probe";
import type { Acquire } from "./lock";
import {
  LAUNCH_POLL_MS, OTHER_LAUNCH_DEADLINE_MS, OWN_LAUNCH_DEADLINE_MS,
} from "./constants";

export interface AppJson { path: string; version: string }

export interface LauncherDeps {
  now(): number;
  sleep(ms: number): Promise<void>;
  probe(): Promise<Probe>;
  readAppJson(): AppJson | null;
  pathExists(p: string): boolean;
  /** Launch the installed app headless. False if it couldn't be started. */
  launchApp(appPath: string): Promise<boolean>;
  /** Open a `vori://` link through the OS. False if nothing handles it. */
  openDeepLink(uri: string): Promise<boolean>;
  /** Run `vori.launchCommand` where the user can see it. */
  runCommand(cmd: string): void;
  lock: { acquire(): Acquire; release(): void };
}

export type StartedBy = "this" | "other" | "command";

export type StartOutcome =
  | { kind: "ready"; probe: Extract<Probe, { kind: "vori" }> }
  | { kind: "portBusy" }
  | { kind: "notInstalled" }
  | { kind: "timedOut"; by: StartedBy }
  | { kind: "cancelled" };

export interface StartOptions {
  launchCommand: string;
  onStarting?(by: StartedBy, deadlineMs: number): void;
  cancelled?(): boolean;
}

export const HEADLESS_LINK = "vori://start?headless=1";
export const OPEN_LINK = "vori://start";

/** Poll /health until vori answers, something else does, or the deadline. */
export async function waitForVori(
  deps: Pick<LauncherDeps, "now" | "sleep" | "probe">, deadlineMs: number,
  by: StartedBy, cancelled: () => boolean = () => false,
): Promise<StartOutcome> {
  const until = deps.now() + deadlineMs;
  for (;;) {
    if (cancelled()) return { kind: "cancelled" };
    const p = await deps.probe();
    if (p.kind === "vori") return { kind: "ready", probe: p };
    if (p.kind === "other") return { kind: "portBusy" };
    if (deps.now() >= until) return { kind: "timedOut", by };
    await deps.sleep(Math.min(LAUNCH_POLL_MS, Math.max(0, until - deps.now())));
  }
}

export async function startVori(deps: LauncherDeps, opts: StartOptions): Promise<StartOutcome> {
  const cancelled = opts.cancelled ?? (() => false);
  const first = await deps.probe();
  if (first.kind === "vori") return { kind: "ready", probe: first };
  if (first.kind === "other") return { kind: "portBusy" };

  const cmd = opts.launchCommand.trim();
  if (cmd) {
    deps.runCommand(cmd);
    opts.onStarting?.("command", OWN_LAUNCH_DEADLINE_MS);
    return waitForVori(deps, OWN_LAUNCH_DEADLINE_MS, "command", cancelled);
  }

  if (deps.lock.acquire() === "held") {
    opts.onStarting?.("other", OTHER_LAUNCH_DEADLINE_MS);
    return waitForVori(deps, OTHER_LAUNCH_DEADLINE_MS, "other", cancelled);
  }
  try {
    let launched = false;
    const app = deps.readAppJson();
    if (app && app.path && deps.pathExists(app.path)) launched = await deps.launchApp(app.path);
    if (!launched) launched = await deps.openDeepLink(HEADLESS_LINK);
    if (!launched) return { kind: "notInstalled" };
    opts.onStarting?.("this", OWN_LAUNCH_DEADLINE_MS);
    return await waitForVori(deps, OWN_LAUNCH_DEADLINE_MS, "this", cancelled);
  } finally {
    deps.lock.release();
  }
}

/** Parse `run/app.json` text; null for anything that isn't `{path, version}`. */
export function parseAppJson(text: string): AppJson | null {
  try {
    const j = JSON.parse(text) as Record<string, unknown>;
    if (typeof j?.path === "string" && j.path && typeof j.version === "string") {
      return { path: j.path, version: j.version };
    }
  } catch { /* fall through */ }
  return null;
}
