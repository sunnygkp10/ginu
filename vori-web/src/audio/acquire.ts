/**
 * Getting a microphone track inside the hidden `audio` window — the
 * constraint sets of browser-audio design.md §5.1/§5.2, and the window
 * manoeuvre WebKit requires in order to hand one over at all.
 *
 * ## The gate, as measured rather than as designed
 *
 * WebKit will not complete a `getUserMedia` while the page's
 * `document.visibilityState` is `"hidden"`. It does not reject: the promise
 * queues, silently, indefinitely, with no prompt and nothing to catch. That
 * is the mechanism behind every measured result —
 * a never-shown window, a shown-then-hidden window, and a window whose
 * bundle identifier already held an allowed TCC entry all produce the same
 * nothing — and it is why the shipped `audio` window, `visible: false` from
 * creation, has never captured anything.
 *
 * A second round of measurement covered what actually restores
 * visibility, with a `visibilitychange` transition log rather than a
 * point-in-time read. The answer is narrow and unwelcome:
 *
 * - **The FIRST `show()` of a window's life flips the page to `visible`.**
 *   That is the one interval in which an acquisition can succeed.
 * - **No later `show()` fires a `visibilitychange` at all.** Not after a
 *   `hide()`, not without one, not on-screen, not off-screen, not
 *   always-on-top, not with `setFocus()`. Five runs, every combination.
 * - The page returns to `hidden` within about a second of that first
 *   interval whatever we do, and never comes back.
 *
 * So there is exactly **one usable acquisition per window lifetime**, and
 * this module cannot change that. It takes the one it can get:
 *
 * - the first acquisition shows the window, acquires, and hides it again
 *   (hiding afterwards is harmless — run D keeps ticking through it);
 * - every later acquisition does not touch the window, because a second
 *   show is measurably inert and would only put a window on the user's
 *   screen for nothing.
 *
 * **A re-acquisition therefore still stalls**, and audio stops at the first
 * posture switch or device change of a session. That is not fixed here and
 * cannot be fixed from this side: the only thing that mints a fresh
 * visibility interval is a fresh window, so the fix is for the shell to
 * destroy and rebuild the `audio` window on a re-acquisition — machinery
 * that already exists for the heartbeat supervisor, but a design decision
 * about §4.3's contract, a visible flash, and a second or two of deaf time,
 * not a patch.
 *
 * ## Off-screen is not off-screen
 *
 * Also measured, and the reason there is a read-back below: macOS does not
 * honour an off-screen position for this window. `(-5000, -5000)` comes
 * back as `(0, 68)` physical the moment the window is shown — the top-left
 * corner of the display. Re-asserting the position while it is shown gets
 * to `(-560, 68)`, about forty logical points still on screen. Runs F and
 * G's "the user never sees it" was never checked and is wrong. The park is
 * still worth doing — forty points of blank sliver for a fraction of a
 * second beats a 320x120 window at the top-left — but it is a mitigation,
 * not concealment, and nothing here should be written as if the window were
 * invisible.
 *
 * ## Why the gate lives here and not in the shell
 *
 * `acquireForPosture` is the only export. The gate is private to this
 * module, so the only way to reach `getUserMedia` from the audio page is
 * through it — a future acquisition path cannot forget the manoeuvre
 * without being written wrong on purpose. Doing it from Rust instead would
 * have meant a new IPC surface in a crate that has no commands at all
 * today, to re-prove from the shell side a mechanism the rig proves from
 * the page side.
 *
 * ## What happens when it goes wrong
 *
 * The invariant is that no failure path leaves a window sitting on the
 * user's screen:
 *
 * - `show()` fails → the acquisition is attempted anyway (outside Tauri
 *   there is no window to show and capture works fine) and the caller is
 *   warned. The symptom is the pre-existing one, a page stuck in `loading`.
 * - the acquisition never settles → a watchdog hides the window anyway
 *   after SHOWN_WATCHDOG_MS. Without it the `finally` never runs and the
 *   sliver stays for the life of the session, which is exactly the failure
 *   this was told not to allow. The timeout is long on purpose: a first
 *   acquisition can legitimately sit on an unanswered macOS microphone
 *   prompt (up to 509s observed, leg 1 finding 3), and while that prompt is
 *   up a visible window is honest rather than a bug. A minute is far longer
 *   than any warm acquisition and far shorter than a session.
 * - `hide()` fails → the window stays shown. Capture is unaffected, and a
 *   page that dies outright is destroyed and rebuilt by the shell's
 *   heartbeat supervisor, which resets the window to `visible: false`.
 * - macOS relocated the window → the position is re-asserted rather than
 *   trusted, and the result is read back.
 * - two acquisitions overlap (a posture control arriving while a
 *   `devicechange` re-acquire is in flight) → only the first acquisition of
 *   the page's life touches the window at all, so there is no second show
 *   to race with, and the show and the hide are serialised on one promise
 *   chain so they cannot overlap each other either.
 */

export type Posture = 'speakers' | 'earphones';

// design.md §5.1's two sets.
export const EARPHONE_CONSTRAINTS: MediaTrackConstraints = {
  echoCancellation: false,
  noiseSuppression: false,
  autoGainControl: false,
  channelCount: 1,
};

// §5.2: "all" is requested first — plain `true` guarantees only
// `remote-only`, and TTS rendered through WebAudio is not a remote track.
// WKWebView falls back to plain `true` (leg 1, settled) — both outcomes are
// handled below, not just the hoped-for one.
export const SPEAKER_CONSTRAINTS_ALL: MediaTrackConstraints = {
  echoCancellation: 'all' as unknown as boolean,
  noiseSuppression: true,
  autoGainControl: true,
  channelCount: 1,
};
export const SPEAKER_CONSTRAINTS_FALLBACK: MediaTrackConstraints = {
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
  channelCount: 1,
};

// -- the off-screen window gate -------------------------------------------

/** The same coordinate `lib.rs`'s AUDIO_WINDOW_POSITION builds the window
 * at. macOS does not honour it — it clamps to (0, 68) physical on show, and
 * to (-560, 68) if re-asserted while shown — so this buys a smaller sliver,
 * not concealment. Asking for a coordinate this far out is still the right
 * ask: the clamp is what it is, and a future undecorated or resized window
 * may well be clamped less. */
const OFF_SCREEN_X = -5000;
const OFF_SCREEN_Y = -5000;
/** How long the window may stay shown waiting on an acquisition that never
 * settles. See the header: long enough not to cut short a real macOS
 * microphone prompt, short enough that a stalled acquisition cannot leave a
 * sliver on screen for the life of the session. */
const SHOWN_WATCHDOG_MS = 60_000;
/** The read-back below is a "has this moved somewhere it could be seen"
 * check, not an equality check. It cannot be an equality check: `lib.rs`
 * positions the window in logical points and this module in physical
 * pixels, so on a 2x display the two legitimately disagree by a factor of
 * two, and both are thousands of points outside any display. A coordinate
 * less negative than this on either axis is near enough to the origin to
 * be worth re-parking. */
const OFF_SCREEN_MARGIN = -2000;

interface TauriPosition {
  x: number;
  y: number;
}
interface TauriWindowHandle {
  label: string;
  show(): Promise<void>;
  hide(): Promise<void>;
  setPosition(position: unknown): Promise<void>;
  outerPosition(): Promise<TauriPosition>;
}
interface TauriWindowModule {
  getCurrentWindow?: () => TauriWindowHandle;
  PhysicalPosition?: new (x: number, y: number) => unknown;
}

/** Feature-detected the same way the rest of the audio page detects Tauri
 * (`window.__TAURI__`, `withGlobalTauri` — vori-web has no
 * `@tauri-apps/api` dependency and this page has no bundler-visible import
 * of one). A plain browser tab — the developer door, §7.2 — returns null
 * and the gate becomes a no-op, which is correct: a tab is a shown window
 * already. */
function tauriWindow(): { win: TauriWindowHandle; Position: NonNullable<TauriWindowModule['PhysicalPosition']> } | null {
  const mod = (window as unknown as { __TAURI__?: { window?: TauriWindowModule } }).__TAURI__?.window;
  if (!mod?.getCurrentWindow || !mod.PhysicalPosition) return null;
  try {
    return { win: mod.getCurrentWindow(), Position: mod.PhysicalPosition };
  } catch {
    return null;
  }
}

export type Warn = (message: string) => void;

// Every window operation runs on this one chain, so the show and the hide
// can never overlap however they were triggered — `show()`/`hide()` are
// awaited IPC calls, and two of them in flight at once would leave the
// window in whichever state happened to finish last.
let tail: Promise<unknown> = Promise.resolve();
// Whether the window's one usable visibility interval has been spent. The
// first show of a window's life is the only one that flips the page to
// `visible`; measured five ways, no later show fires a `visibilitychange`
// at all. So the manoeuvre runs once and then stands down — repeating it
// would put a sliver on the user's screen and change nothing.
let gateSpent = false;
let shown = false;
let watchdog: ReturnType<typeof setTimeout> | null = null;

function serialise<T>(op: () => Promise<T>): Promise<T> {
  const run = tail.then(op, op);
  tail = run.catch(() => undefined);
  return run;
}

async function showOffScreen(warn: Warn): Promise<void> {
  const t = tauriWindow();
  if (t === null) return;
  try {
    await t.win.setPosition(new t.Position(OFF_SCREEN_X, OFF_SCREEN_Y));
    await t.win.show();
  } catch (e) {
    warn(`could not show the audio window off-screen for capture: ${String(e)}`);
    return;
  }
  // Read back rather than trust. If macOS moved the window onto a display
  // (it does that to off-screen windows when a display is disconnected),
  // this is the moment it would become visible to the user, and the moment
  // to put it back.
  try {
    const at = await t.win.outerPosition();
    if (at.x > OFF_SCREEN_MARGIN || at.y > OFF_SCREEN_MARGIN) {
      warn(`the audio window was relocated to (${at.x}, ${at.y}) — parking it off-screen again`);
      await t.win.setPosition(new t.Position(OFF_SCREEN_X, OFF_SCREEN_Y));
    }
  } catch {
    // Diagnostics only — a failed read-back is not a reason to abandon an
    // acquisition that is otherwise about to succeed.
  }
}

async function hideAgain(warn: Warn): Promise<void> {
  const t = tauriWindow();
  if (t === null) return;
  try {
    await t.win.hide();
  } catch (e) {
    warn(`could not hide the audio window after capture: ${String(e)}`);
  }
}

/** Runs `fn` with this window shown, and hides it again afterwards —
 * including when `fn` throws, which is the whole reason this is a wrapper
 * and not two calls at the call site, and including when `fn` never settles
 * at all, which is what the watchdog is for. Does nothing at all once the
 * window's one visibility interval has been spent. */
async function withWindowShown<T>(warn: Warn, fn: () => Promise<T>): Promise<T> {
  if (gateSpent || tauriWindow() === null) return fn();
  gateSpent = true;
  await serialise(async () => {
    shown = true;
    await showOffScreen(warn);
  });
  // Two paths lead here — the acquisition settling, and the watchdog firing
  // because it never did. Whichever arrives first hides the window; the
  // other finds `shown` already false and does nothing.
  const hide = () =>
    serialise(async () => {
      if (!shown) return;
      shown = false;
      if (watchdog !== null) clearTimeout(watchdog);
      watchdog = null;
      await hideAgain(warn);
    });
  watchdog = setTimeout(() => {
    warn(`the microphone has not answered in ${SHOWN_WATCHDOG_MS / 1000}s — hiding the audio window`);
    void hide();
  }, SHOWN_WATCHDOG_MS);
  try {
    return await fn();
  } finally {
    await hide();
  }
}

/** Acquire a fresh microphone track for `posture` (design.md §5.1/§5.2).
 * Earphones is the one constraint set (§2's default). Speakers tries
 * `echoCancellation: "all"` first and falls back to plain `true` on
 * `OverconstrainedError` or a `TypeError` from an engine whose IDL
 * predates the string form — the fallback §5.2 names, not a guess.
 *
 * All three `getUserMedia` calls are one logical acquisition and share one
 * show/hide: the fallback chain must not hide the window between its own
 * attempts, or the retry would be acquiring in exactly the state that
 * cannot acquire. */
export async function acquireForPosture(
  posture: Posture,
  warn: Warn = () => {},
): Promise<{ stream: MediaStream; constraints: MediaTrackConstraints }> {
  return withWindowShown(warn, async () => {
    if (posture === 'earphones') {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: EARPHONE_CONSTRAINTS });
      return { stream, constraints: EARPHONE_CONSTRAINTS };
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: SPEAKER_CONSTRAINTS_ALL });
      return { stream, constraints: SPEAKER_CONSTRAINTS_ALL };
    } catch (e) {
      const name = e instanceof DOMException ? e.name : e instanceof TypeError ? 'TypeError' : '';
      if (name !== 'OverconstrainedError' && name !== 'TypeError') throw e;
      const stream = await navigator.mediaDevices.getUserMedia({ audio: SPEAKER_CONSTRAINTS_FALLBACK });
      return { stream, constraints: SPEAKER_CONSTRAINTS_FALLBACK };
    }
  });
}
