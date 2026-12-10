//! Thin shell (frontend-arch §8.1): window, tray, deep link, global mute
//! shortcut, single instance. It does not manage models, the CLI, or the
//! server — on the Mac the server is still started by the `vori` command.
//!
//! One crate, two shells. On the Mac everything below runs. On iOS none of
//! it does: the phone build is a window and nothing else, pointed at the
//! pairing gate on remote.vori.dev (tauri.ios.conf.json), which owns its own
//! connection and has no use for a tray, a global shortcut or a second-launch
//! guard. `mobile_entry_point` is what exports the `start_app` symbol
//! gen/apple/Sources/ginu-desktop/main.mm calls; on desktop the attribute is
//! not applied and main.rs calls `run` directly, exactly as before.

// The shell's own state, all of it desktop-only: the phone build is a window
// pointed at a remote page and has no home directory, no session and no
// microphone of its own to supervise.
#[cfg(desktop)]
mod firstrun;
#[cfg(desktop)]
mod headless;
#[cfg(desktop)]
mod idle;
#[cfg(desktop)]
mod menu;
// macOS only: Windows and Linux installs aren't translocated or DMG-mounted
// the way a macOS one is, and neither ships a `.app` bundle for this to walk
// up from.
#[cfg(all(desktop, target_os = "macos"))]
mod move_to_applications;
#[cfg(desktop)]
mod supervisor;
#[cfg(desktop)]
mod updates;

#[cfg(desktop)]
use std::sync::{Arc, Mutex};
#[cfg(desktop)]
use std::time::{Duration, Instant};

#[cfg(desktop)]
use tauri::{
    image::Image,
    menu::{Menu, MenuItem},
    tray::TrayIconBuilder,
    utils::config::BackgroundThrottlingPolicy,
    AppHandle, Emitter, Listener, Manager, Runtime, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder, WindowEvent,
};
#[cfg(all(desktop, target_os = "macos"))]
use tauri_plugin_deep_link::DeepLinkExt;
#[cfg(desktop)]
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

#[cfg(desktop)]
use serde::Serialize;

// ---------------------------------------------------------------------------
// The shell's own log (§1 #10, G12)
// ---------------------------------------------------------------------------
//
// Every fallback this crate takes — a missing tray host, a taken hotkey, a
// failed audio-window rebuild, an unconfigured updater — used to go through
// a bare `eprintln!`. On a release Windows build that is `windows_subsystem
// = "windows"` (main.rs), so nothing owns stdout/stderr at all and the line
// goes nowhere; a Finder launch on macOS sends it to `/dev/null` the same
// way. `session.log` (supervisor.rs) is the *engine's* log and was never a
// home for these — they are the shell's own diagnostics, about things the
// engine never sees. `shell_log` gives them a file that exists regardless
// of how the app was launched.

/// `~/.vori/logs/shell.log`. Alongside `supervisor::log_path`'s
/// `session.log`, not merged with it — the two processes writing to one file
/// without coordination is how a log gets interleaved mid-line.
#[cfg(desktop)]
fn shell_log_path() -> std::path::PathBuf {
    firstrun::home().join("logs").join("shell.log")
}

/// Writes `msg` to `shell_log_path()` (best-effort — a failure here must
/// never be the reason something else silently drops its own log line) and
/// to stderr, for the debug builds and terminal launches where that still
/// reaches somewhere.
#[cfg(desktop)]
pub(crate) fn shell_log(msg: &str) {
    eprintln!("{msg}");
    let path = shell_log_path();
    if let Some(dir) = path.parent() {
        let _ = firstrun::ensure_dir(dir);
    }
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&path) {
        use std::io::Write;
        let _ = writeln!(f, "{} {msg}", firstrun::now_iso());
    }
}

/// Logs `msg` and shows it in a native message box before exiting — for the
/// one failure so early that no Tauri window, dialog plugin or webview
/// exists to show anything through (§1 #10, G12): `builder.build()` itself
/// failing, which happens when the system has no working WebView runtime at
/// all (a missing or broken WebView2 on Windows, `webkit2gtk` failing to
/// load on Linux). Before this it was `.expect(...)`, a bare panic — on a
/// release Windows build that is `windows_subsystem = "windows"`, so the app
/// simply vanished with nothing on screen and nothing in a console to read.
#[cfg(desktop)]
fn fatal_setup_failure(msg: &str) -> ! {
    shell_log(&format!("Ginu cannot start: {msg}"));
    native_message_box("Ginu cannot start", msg);
    std::process::exit(1);
}

/// `MessageBoxW` (`user32.dll`), hand-declared the same way the Job Object
/// calls in `supervisor.rs` are — this is the one place in the crate a
/// dialog has to work with no webview and no Tauri plugin available yet.
#[cfg(all(desktop, windows))]
fn native_message_box(title: &str, body: &str) {
    use std::os::windows::ffi::OsStrExt;
    fn wide(s: &str) -> Vec<u16> {
        std::ffi::OsStr::new(s)
            .encode_wide()
            .chain(std::iter::once(0))
            .collect()
    }
    const MB_OK: u32 = 0x0000_0000;
    const MB_ICONERROR: u32 = 0x0000_0010;
    extern "system" {
        fn MessageBoxW(hwnd: isize, text: *const u16, caption: *const u16, utype: u32) -> i32;
    }
    let text = wide(body);
    let caption = wide(title);
    // SAFETY: two null-terminated UTF-16 buffers kept alive for the call,
    // and a null hwnd (no owner window) is an explicitly documented,
    // ordinary case for MessageBoxW.
    unsafe {
        MessageBoxW(0, text.as_ptr(), caption.as_ptr(), MB_OK | MB_ICONERROR);
    }
}

/// `NSAlert` has no free-standing C entry point; `osascript` is the smallest
/// way to reach one without a window or an `NSApplication` already running,
/// same spirit as `open_privacy_settings` shelling out to `open` elsewhere
/// in this file.
#[cfg(all(desktop, target_os = "macos"))]
fn native_message_box(title: &str, body: &str) {
    fn quoted(s: &str) -> String {
        format!("\"{}\"", s.replace('\\', "\\\\").replace('"', "\\\""))
    }
    let script = format!(
        "display alert {} message {} as critical",
        quoted(title),
        quoted(body)
    );
    let _ = std::process::Command::new("osascript")
        .args(["-e", &script])
        .status();
}

/// `zenity` is not guaranteed present, but it ships with GNOME and most
/// desktop distros' base install; if it is missing this call simply fails
/// and the box is skipped — `shell_log` above has already written the
/// reason to `shell.log` either way.
#[cfg(all(desktop, target_os = "linux"))]
fn native_message_box(title: &str, body: &str) {
    let _ = std::process::Command::new("zenity")
        .args(["--error", "--title", title, "--text", body])
        .status();
}

/// The four first-run steps, in order — `vori/onboarding/record.py`'s `STEPS`.
/// The shell seeds them all `pending` at the gate and never touches them
/// again; the session owns every later transition.
#[cfg(desktop)]
const STEPS: [&str; 4] = ["prereqs", "engine", "import", "finish"];

/// The four voice states, drawn as the face in its state colour. The page
/// emits `vori://activity` whenever session.activity changes.
#[cfg(desktop)]
fn tray_icon(activity: &str) -> Option<Image<'static>> {
    let bytes: &[u8] = match activity {
        "listening" | "hearing" => include_bytes!("../icons/tray/listening.png"),
        "thinking" | "tool" => include_bytes!("../icons/tray/thinking.png"),
        "speaking" => include_bytes!("../icons/tray/speaking.png"),
        "muted" => include_bytes!("../icons/tray/muted.png"),
        _ => return None,
    };
    Image::from_bytes(bytes).ok()
}

// browser-audio design.md §3.1/§3.4, Step 4a. The hidden audio window's
// label, size and position, and the heartbeat supervisor's two intervals.
// Size is a stated guess (assumption 35), not tuned to anything. The
// heartbeat intervals are also a stated guess (assumption 34): eight
// seconds is two watchdog `stall_after` periods (vori/watchdog.py
// `stall_after` 4.0s) so the session's own audio watchdog reports a stall
// before the shell rebuilds the window, not after — named constants so
// both are easy to revisit once real data exists.
// The POSITION is no longer a guess: it is measured. WebKit
// will not complete a `getUserMedia` while the page's
// `document.visibilityState` is "hidden" — it does not reject, the promise
// simply queues forever, which is why this window, `visible: false` from
// creation, has never captured anything. Only the FIRST `show()` of a
// window's life flips the page to visible; no later show fires a
// `visibilitychange` at all. The audio page therefore spends that one
// interval on its first acquisition (vori-web/src/audio/acquire.ts).
//
// The position is baked in here, at build time, so the window is asking to
// be as far out as it can be before it is ever shown, rather than relying
// on a `setPosition()` landing first. Be clear about what it buys, though:
// **macOS does not honour it.** A decorated window asking for
// (-5000, -5000) is clamped to (0, 68) physical the moment it is shown, and
// re-asserting the position while it is shown only reaches (-560, 68) —
// about forty logical points still on screen. So this is a smaller sliver
// for a fraction of a second, not concealment, and nothing downstream
// should be written as if this window were invisible. Making it genuinely
// unnoticeable (undecorated, or one pixel, or transparent) is an open
// question, not a solved one.
#[cfg(desktop)]
const AUDIO_WINDOW_LABEL: &str = "audio";
#[cfg(desktop)]
const AUDIO_WINDOW_SIZE: (f64, f64) = (320.0, 120.0);
#[cfg(desktop)]
const AUDIO_WINDOW_POSITION: (f64, f64) = (-5000.0, -5000.0);
#[cfg(desktop)]
const AUDIO_HEARTBEAT_TIMEOUT: Duration = Duration::from_secs(8);
#[cfg(desktop)]
const AUDIO_HEARTBEAT_POLL: Duration = Duration::from_secs(1);
/// How often the headless idle-exit loop polls `/health` (T8). Coarser than
/// the audio heartbeat above: nothing about §2.4's 15-minute idle window
/// needs sub-second resolution, and this is a network round trip rather
/// than an in-process event.
#[cfg(desktop)]
const IDLE_POLL_INTERVAL: Duration = Duration::from_secs(30);

// One Rust binary serves the production app and the browser-audio research
// builds (soak, rig, leak, spike — src-tauri/tauri.*.conf.json); `--config`
// deep-merges each of those over this file, so only the production build
// keeps `identifier: "ai.ginu.app"` while every research config overrides
// it to its own `dev.vori.<name>` (already true today — that's how macOS
// keeps their TCC/keychain state apart). The hidden `audio` window
// (production only, design.md §3.1) is gated on that identifier rather
// than on a new field: Tauri's `Config`/`WindowConfig` structs are
// `deny_unknown_fields`, so a bespoke flag can't be added to `app.*`
// without vendoring the crate, and the research configs already define
// their own single window and want no part of this one — reusing the
// identifier they already declare is the smallest config-driven check
// that works, with nothing new for the next `tauri.*.conf.json` to
// remember to set.
#[cfg(desktop)]
const PRODUCTION_IDENTIFIER: &str = "ai.ginu.app";

/// Builds the hidden `audio` window (design.md §3.1): `visible: false` from
/// creation, `backgroundThrottling: "disabled"` on the builder and never
/// toggled afterward (§3.5 condition 2, the Electron bugs behind "never
/// toggled" are), pointed at
/// `audio.html` (already built for Steps 2/3). Used both at startup and by
/// the heartbeat supervisor, which destroys and rebuilds this same shape
/// rather than trying to repair whatever's left of a wedged webview.
///
/// It is still `visible: false` here — §3.1's shipped default — but that is
/// now the window's *resting* state rather than its permanent one: the page
/// shows it for its first `getUserMedia` and hides it again (see
/// AUDIO_WINDOW_POSITION above for the measurement, and
/// `capabilities/audio.json` for the window permissions that let the page do
/// it). §3.6's "show it once on first run" fallback turns out to be closer
/// to right than the alternative that replaced it — but for a different
/// reason, and it is not sufficient: one show buys one acquisition, and a
/// posture switch or a device change still stalls. The only thing that mints
/// a second usable interval is a second window, so a real fix means
/// destroying and rebuilding this window on re-acquisition — the heartbeat
/// supervisor below already does exactly that, for a different reason. That
/// is a design decision, and this comment is
/// where it is put.
///
/// `focusable(false)` is there because on macOS Tauri's `show()` is
/// `makeKeyAndOrderFront:` (tao `platform_impl/macos/window.rs`
/// `set_visible`), so without it this window takes key focus off `main`
/// every time it is shown — out from under someone mid-sentence in the
/// composer. That is one show per app launch today and would be one per
/// re-acquisition under any fix that mints fresh windows, so it is worth
/// having either way. tao's custom NSWindow answers `canBecomeKeyWindow`
/// from exactly this flag, so the window is still ordered front without
/// becoming key, and being ordered front is what puts the page into the
/// `visible` state the capture gate wants.
#[cfg(desktop)]
fn spawn_audio_window<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<WebviewWindow<R>> {
    let win = WebviewWindowBuilder::new(
        app,
        AUDIO_WINDOW_LABEL,
        WebviewUrl::App("audio.html".into()),
    )
    .title("Ginu audio")
    .inner_size(AUDIO_WINDOW_SIZE.0, AUDIO_WINDOW_SIZE.1)
    .position(AUDIO_WINDOW_POSITION.0, AUDIO_WINDOW_POSITION.1)
    .visible(false)
    .focusable(false)
    .background_throttling(BackgroundThrottlingPolicy::Disabled)
    .build()?;

    // design.md §3.2: nothing visible can ask this window to close, but it
    // refuses anyway — only Quit (app.exit, which tears the whole process
    // down without routing through this handler) ends its life.
    win.on_window_event(|event| {
        if let WindowEvent::CloseRequested { api, .. } = event {
            api.prevent_close();
        }
    });

    Ok(win)
}

// ---------------------------------------------------------------------------
// The gate (onboarding design §2.4, §3.4)
// ---------------------------------------------------------------------------

/// What the page reads to decide what to render before anything else exists
/// (§3.4). The first five fields are the design's; the rest are additive and
/// exist because the gate has to be able to draw itself correctly on a
/// *re-presentation* (§2.5) as well as on a true first run:
/// `needs_reaccept` and `previous_version` for the "the agreement changed"
/// banner, and `reporting_enabled` so the switch is pre-set to the choice
/// already on record — a change of terms is not a reason to flip a decision
/// the user made.
#[cfg(desktop)]
#[derive(Clone, Debug, Serialize)]
pub struct FirstRunState {
    stage: supervisor::Stage,
    agreement: firstrun::Agreement,
    app_version: String,
    home: String,
    attached_external: bool,
    failure: Option<supervisor::Failure>,
    completed: bool,
    needs_reaccept: bool,
    previous_version: String,
    reporting_enabled: bool,
    /// Whether the gate was ever answered. Unanswered reads `reporting_enabled`
    /// false, which the page must not mistake for a choice to stay off.
    reporting_decided: bool,
    /// Absent when this build ships no agreement text at all. The page shows
    /// that as a refusal rather than a gate it could never get past.
    legal: Option<firstrun::Legal>,
}

/// The gate's own state, before the supervisor has anything to say. Returns
/// `Gate` whenever the record does not hold an acceptance of the text this
/// build ships; otherwise defers to the supervisor's stage.
#[cfg(desktop)]
fn gate_state<R: Runtime>(app: &AppHandle<R>, sup: &supervisor::Supervisor) -> FirstRunState {
    let legal = firstrun::shipped_legal();
    let rec = firstrun::load().ok().flatten();
    let status = sup.status();

    let accepted = match (&rec, &legal) {
        (Some(rec), Some(legal)) => rec.accepted() && firstrun::matches_shipped(rec, legal),
        _ => false,
    };
    let previous_version = rec
        .as_ref()
        .map(|r| r.agreement.version.clone())
        .unwrap_or_default();
    // "Re-accept" is only the right word when there was an acceptance to
    // supersede. A fresh home is a first run, not a changed agreement.
    let needs_reaccept = !accepted
        && rec
            .as_ref()
            .map(firstrun::FirstRunRecord::accepted)
            .unwrap_or(false);

    FirstRunState {
        stage: if accepted {
            status.stage
        } else {
            supervisor::Stage::Gate
        },
        agreement: rec
            .as_ref()
            .map(|r| r.agreement.clone())
            .unwrap_or_default(),
        app_version: app.package_info().version.to_string(),
        home: firstrun::home().display().to_string(),
        attached_external: status.attached_external,
        failure: status.failure,
        completed: rec.as_ref().map(|r| r.completed()).unwrap_or(false),
        needs_reaccept,
        previous_version,
        reporting_enabled: rec
            .as_ref()
            // An unanswered gate reads as no here; the page starts the
            // switch on by default and uses `reporting_decided` to know
            // whether this value is a recorded answer.
            .map(|r| r.reporting.decided_at.is_some() && r.reporting.enabled)
            .unwrap_or(false),
        reporting_decided: rec
            .as_ref()
            .map(|r| r.reporting.decided_at.is_some())
            .unwrap_or(false),
        legal,
    }
}

/// The running app's own version, for Settings › Updates. The session's
/// `__version__` is whatever that process imported, which an attached
/// terminal session can leave behind the app it is attached to.
#[cfg(desktop)]
#[tauri::command]
fn app_version(app: AppHandle) -> String {
    app.package_info().version.to_string()
}

#[cfg(desktop)]
#[tauri::command]
fn first_run_state(
    app: AppHandle,
    sup: tauri::State<'_, supervisor::Supervisor>,
) -> FirstRunState {
    gate_state(&app, &sup)
}

/// Accept, and start. §2.4 in order: verify the hashes against the text this
/// build shipped, write the record, spawn the session, return.
///
/// The hash check is the whole point of the command existing at all. Without
/// it the record says only "some page claimed the user agreed to something",
/// which is not evidence and would not survive being asked about.
///
/// **Must stay `async fn`.** Repro: real Windows Server 2022 box, CodeBuild
/// installer 7268544d — clicking "Accept and continue" wrote
/// `~/.vori/first-run.json` (so this command *started*) and then hung on
/// "accepting…" forever: no `~/.vori/logs` dir and no python process, i.e.
/// `start_session_async` below was never reached. This command calls
/// `ensure_audio_window` → `spawn_audio_window` → `WebviewWindowBuilder::build`,
/// and Tauri's own docs warn that building a window from a synchronous
/// `#[tauri::command]` can deadlock on Windows: a sync command runs inline on
/// the thread that received the IPC call, but creating a WebView2 window
/// needs to reach the main/event-loop thread, and if that IPC call is itself
/// running there the wait never resolves. Declaring the command `async`
/// makes Tauri dispatch it onto the async runtime instead of running it
/// inline, which is what unblocks the window creation. macOS never showed
/// this because AppKit's window creation doesn't have the same reentrancy
/// hazard. Any other `#[tauri::command]` that can reach `ensure_audio_window`
/// / `arm_audio_now` / `spawn_audio_window` needs the same treatment — see
/// `arm_audio` below. `decline_agreement` and `restart_session` do not touch
/// window creation and are unaffected.
#[cfg(desktop)]
#[tauri::command(rename_all = "snake_case")]
#[allow(clippy::too_many_arguments)]
async fn accept_agreement(
    app: AppHandle,
    sup: tauri::State<'_, supervisor::Supervisor>,
    terms_version: String,
    terms_sha256: String,
    privacy_version: String,
    privacy_sha256: String,
    reporting_enabled: bool,
    disclosure_version: String,
) -> Result<(), String> {
    let legal = firstrun::shipped_legal().ok_or_else(|| {
        "this build ships no agreement text, so there is nothing to accept".to_string()
    })?;
    if terms_version != legal.terms.version
        || terms_sha256 != legal.terms.sha256
        || privacy_version != legal.privacy.version
        || privacy_sha256 != legal.privacy.sha256
        || disclosure_version != legal.disclosure_version
    {
        return Err(
            "the agreement on screen is not the one this build ships; nothing was recorded"
                .to_string(),
        );
    }

    let now = firstrun::now_iso();
    let app_version = app.package_info().version.to_string();
    // Read-modify-write, not overwrite: a re-acceptance after a terms change
    // happens on a home where first run already finished, and §2.5 is explicit
    // that the steps are untouched by it — an upgrade never re-asks for
    // prerequisites, engine or import.
    let mut rec = firstrun::load()
        .map_err(|e| format!("Ginu can't read {}: {e}", firstrun::record_path().display()))?
        .unwrap_or_default();
    rec.schema = firstrun::SCHEMA;
    rec.agreement = firstrun::Agreement {
        version: legal.terms.version.clone(),
        sha256: legal.terms.sha256.clone(),
        accepted_at: Some(now.clone()),
        app_version: app_version.clone(),
        declined_at: None,
    };
    rec.privacy_notice = legal.privacy.clone();
    rec.reporting = firstrun::Reporting {
        enabled: reporting_enabled,
        disclosure_version,
        decided_at: Some(now.clone()),
        app_version,
        changed_at: rec.reporting.changed_at.clone(),
    };
    if rec.steps.is_empty() {
        for step in STEPS {
            rec.steps.insert(step.to_string(), "pending".to_string());
        }
    }
    firstrun::save(&rec)
        .map_err(|e| format!("Ginu can't write to {}: {e}", firstrun::home().display()))?;

    // The microphone waits for the gate: no audio window exists before this
    // point, so no TCC dialog can precede the agreement (§7.1, ON-1).
    ensure_audio_window(&app);

    // Spawning polls for up to sixty seconds. Returning first and letting
    // `vori://supervisor` carry the rest is what lets the page put up the
    // loading screen instead of freezing on the invoke.
    start_session_async(sup.inner().clone());
    Ok(())
}

/// Decline, and go. ON-6: nothing is left under the vori home but the decline
/// marker — no vault, no lock, no recordings directory, because the session
/// that creates all three was never started.
///
/// On a home that already holds a completed first run (a decline of *changed*
/// terms, §2.5) the rest of the record is kept and only the acceptance is
/// cleared. Erasing someone's import history to record that they said no to a
/// new version of the terms would be a worse answer than the one the design
/// spells out for the fresh-home case.
///
/// Audited against the Windows `accept_agreement` deadlock above (see its
/// doc comment): this command never calls `ensure_audio_window` or
/// `spawn_audio_window`, so it stays a plain sync command.
#[cfg(desktop)]
#[tauri::command]
fn decline_agreement(app: AppHandle) -> Result<(), String> {
    let version = firstrun::shipped_legal()
        .map(|l| l.terms.version)
        .unwrap_or_default();
    let mut rec = firstrun::load().ok().flatten().unwrap_or_default();
    rec.schema = firstrun::SCHEMA;
    rec.agreement.version = version;
    rec.agreement.accepted_at = None;
    rec.agreement.declined_at = Some(firstrun::now_iso());
    firstrun::save(&rec)
        .map_err(|e| format!("Ginu can't write to {}: {e}", firstrun::home().display()))?;
    // Through `quit_now`, not a bare `app.exit(0)`: stop the session first.
    quit_now(&app);
    Ok(())
}

// ---------------------------------------------------------------------------
// Native controls (onboarding design §11)
// ---------------------------------------------------------------------------

/// The session's own version string, as the page reported it from `hello`.
///
/// The shell cannot know this: the session is a child process it talks to by
/// signal and by `GET /`, and the version lives in the hello frame the *page*
/// receives. So the page tells us, and About shows what it was told. Empty
/// until a session has been live this launch.
#[cfg(desktop)]
static SESSION_VERSION: Mutex<String> = Mutex::new(String::new());

/// §11.3 (ON-39). One version, or two when they disagree.
///
/// Two versions on screen looks like a bug and is not one: the shell and the
/// session are separately installable today, and a shell that guessed at a
/// single number would be reporting something it does not know. Showing both
/// is the honest form until updates-and-distribution's FR-1 makes them one
/// string, and then this reads as one line again on its own.
#[cfg(desktop)]
fn about_line(app_version: &str, session_version: &str) -> String {
    if session_version.is_empty() || session_version == app_version {
        format!("Ginu {app_version}")
    } else {
        format!("Ginu {app_version} · session {session_version}")
    }
}

#[cfg(desktop)]
fn show_about<R: Runtime>(app: &AppHandle<R>) {
    use tauri_plugin_dialog::DialogExt;
    let session = SESSION_VERSION.lock().map(|v| v.clone()).unwrap_or_default();
    let line = about_line(&app.package_info().version.to_string(), &session);
    app.dialog()
        .message(line)
        .title("About Ginu")
        // Non-blocking: this runs on the main thread, and a modal that blocks
        // it would stop the window rendering behind the dialog.
        .show(|_| {});
}

/// §11.4 (ON-38, ON-42). Ask the session; fall back to a native dialog.
///
/// The real check lives in the session — it is the half that knows the running
/// version, owns the cache and writes the slice — so the menu item's job is to
/// ask for one. That is the whole of the seam (updates-and-distribution §2.5):
/// emit `vori://check-for-update`, the page dispatches the `update_check` act,
/// and the answer arrives on the `updates` slice like any other. Nothing comes
/// back through the shell.
///
/// With no page loaded there is nothing to carry the request, and ON-42 still
/// wants the item to work — so that case gets the native dialog, which says it
/// cannot check rather than inventing an "up to date".
#[cfg(desktop)]
fn show_update_check<R: Runtime>(app: &AppHandle<R>) {
    if app.get_webview_window("main").is_some() {
        let _ = app.emit(updates::EVENT_CHECK, ());
        return;
    }
    use tauri_plugin_dialog::DialogExt;
    let body = updates::dialog_body(&app.package_info().version.to_string());
    app.dialog()
        .message(body)
        .title("Check for Update")
        .show(|_| {});
}

/// Menu ⌘⇧R and the tray's Restart session. Refused visibly — a menu item that
/// silently does nothing is worse than one that says why it cannot.
#[cfg(desktop)]
fn menu_restart<R: Runtime>(app: &AppHandle<R>) {
    use tauri_plugin_dialog::DialogExt;
    let sup = match app.try_state::<supervisor::Supervisor>() {
        Some(sup) => sup.inner().clone(),
        None => return,
    };
    if sup.attached_external() {
        app.dialog()
            .message("This session was started from a terminal; restart it there.")
            .title("Restart session")
            .show(|_| {});
        return;
    }
    std::thread::spawn(move || {
        let _ = sup.restart_session();
    });
}

/// Stop the session and release the microphone. Shared by the two ways out —
/// Quit, and the update-restart path — because both need exactly this, in
/// exactly this order, before anything else happens.
///
/// Order matters and is the whole reason this exists. Stop the session first —
/// otherwise `app.exit(0)` orphans a child that keeps the vault lock and port
/// 8765 until someone finds it with `pgrep`. Then destroy the audio window,
/// which is what releases the microphone; a process that exits with the
/// recording indicator still lit is a bug report about spying, not about
/// shutdown.
#[cfg(desktop)]
pub(crate) fn stop_session_for_exit<R: Runtime>(app: &AppHandle<R>) {
    if let Some(sup) = app.try_state::<supervisor::Supervisor>() {
        sup.quit();
    }
    if let Some(win) = app.get_webview_window(AUDIO_WINDOW_LABEL) {
        let _ = win.destroy();
    }
}

/// Every way out of the app lands here (ON-37, §3.3): the menu's Quit, the
/// tray's Quit, ⌘Q, and `RunEvent::ExitRequested` for anything else.
/// Idempotent, because the exit paths overlap. The menu and tray's Quit
/// items no longer call this directly — `quit_with_confirm` below asks
/// first when VS Code is connected (§2.4, T8) and calls this once the
/// answer is yes, or immediately when there's nothing to confirm.
///
/// **This is also where a staged update is installed** (updates-and-distribution
/// §5.1 step 3, D5; FR-10). A Tauri update replaces the `.app` bundle on disk;
/// a process whose executable pages are replaced underneath it keeps the old
/// inode alive, but any later page-in that fails code-signature validation is a
/// kill, not an error. So the swap happens at the one moment the app is on its
/// way out anyway, after the session is already stopped — never mid-session,
/// never while a voice session is live or a worker is running, and never
/// because the updater decided it was time. `install_staged` is a no-op when
/// nothing is staged, which is almost every quit.
///
/// The window's own close button does NOT reach here: `CloseRequested` is
/// intercepted and hides the window instead (app-owns D12), which is why an app
/// can run for weeks without ever installing. The lever for that is **Restart
/// now** on the settings group, which is a restart the user initiates — the
/// updater never forces one.
///
/// Hides the window on this (the caller's, normally the UI) thread and does
/// the rest — stopping the session, installing a staged update, the final
/// `app.exit` — off it, on a spawned one (§1 #12, G14). `Supervisor::stop`
/// waits up to `stop_grace` (10 s) for the engine to exit and, on Windows,
/// used to have no real signal to send it at all (`interrupt` was a no-op
/// there — see its doc comment, now fixed), so choosing Quit ran out that
/// whole ten seconds with the window frozen before the window ever
/// disappeared. Hiding first makes Quit look instant regardless of how long
/// the engine actually takes to stop behind it. Where this is reached from
/// `RunEvent::ExitRequested`, the caller must pair it with
/// `api.prevent_exit()` — otherwise Tauri's own default exit races this
/// function's background thread and can tear the process down before the
/// engine has been asked to stop at all.
#[cfg(desktop)]
fn quit_now<R: Runtime>(app: &AppHandle<R>) {
    use std::sync::atomic::{AtomicBool, Ordering};
    static QUITTING: AtomicBool = AtomicBool::new(false);
    if QUITTING.swap(true, Ordering::SeqCst) {
        return;
    }
    shell_log("quit: requested");
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.hide();
    }
    let app = app.clone();
    let hard_app = app.clone();
    drive_quit(
        QUIT_DEADLINE,
        shell_log,
        {
            let app = app.clone();
            move || {
                stop_session_for_exit(&app);
                shell_log("quit: session stopped");
                if updates::install_staged() {
                    shell_log("quit: staged update installed");
                } else {
                    shell_log("quit: no staged update to install");
                }
            }
        },
        // This lands back in the run callback as `ExitRequested { code: Some(0) }`,
        // which `exit_decision` lets through.
        move || app.exit(0),
        move || {
            if let Some(sup) = hard_app.try_state::<supervisor::Supervisor>() {
                sup.hard_kill();
            }
            std::process::exit(0);
        },
    );
}

/// How long a quit may take, end to end, before the process is taken down
/// regardless: the engine's 10 s `stop_grace`, plus room for the SIGKILL and
/// a staged-update install.
#[cfg(desktop)]
const QUIT_DEADLINE: std::time::Duration = std::time::Duration::from_secs(15);

/// The quit sequence with a floor under it. `QUITTING` latches before the
/// work starts, so if `work` panics or hangs (a stuck `install_staged`, a
/// supervisor that never returns) and nothing else exits the process, every
/// later Quit is a silent no-op: a hidden window, a live tray, the original
/// beta symptom. Hence two guarantees, each logged:
///
/// - a panic in `work` is caught and the sequence continues to `exit`;
/// - an independent watchdog calls `hard` after `deadline` whatever else
///   happens, including `exit` not ending the process. `hard` must end the
///   process; it is the caller's job to kill the engine inside it first.
#[cfg(desktop)]
fn drive_quit(
    deadline: std::time::Duration,
    log: fn(&str),
    work: impl FnOnce() + Send + 'static,
    exit: impl FnOnce() + Send + 'static,
    hard: impl FnOnce() + Send + 'static,
) {
    std::thread::spawn(move || {
        std::thread::sleep(deadline);
        log(&format!(
            "quit: still running after {}s, forcing exit",
            deadline.as_secs_f32()
        ));
        hard();
    });
    std::thread::spawn(move || {
        if std::panic::catch_unwind(std::panic::AssertUnwindSafe(work)).is_err() {
            log("quit: teardown panicked, exiting anyway");
        }
        log("quit: exiting with code 0");
        exit();
    });
}

/// The run callback, as a function so a test can drive it. Every
/// `ExitRequested` is decided by `exit_decision`: a quit the app asked for
/// passes, one the OS asked for is cancelled and handed to `quit` (which is
/// `quit_now` in the app). This wiring is what e415f806 fixed; it used to
/// cancel and re-quit unconditionally, so `app.exit(0)` could never end the
/// process.
#[cfg(desktop)]
fn handle_run_event<R: Runtime>(
    app: &AppHandle<R>,
    event: tauri::RunEvent,
    quit: impl FnOnce(&AppHandle<R>),
) {
    if let tauri::RunEvent::ExitRequested { api, code, .. } = event {
        on_exit_requested(code, || api.prevent_exit(), || quit(app));
    }
}

#[cfg(desktop)]
fn on_exit_requested(code: Option<i32>, prevent: impl FnOnce(), quit: impl FnOnce()) {
    match exit_decision(code) {
        ExitAction::Allow => {
            shell_log(&format!("quit: exit allowed, code {code:?}"));
        }
        ExitAction::RouteThroughQuit => {
            prevent();
            quit();
        }
    }
}

/// What the run callback does with an `ExitRequested`.
#[cfg(desktop)]
#[derive(Debug, PartialEq, Eq)]
enum ExitAction {
    /// Let Tauri exit (or relaunch) the process now.
    Allow,
    /// Cancel the exit and run `quit_now`, which exits itself once the
    /// session is stopped.
    RouteThroughQuit,
}

/// `code` is `Some` only when the app itself asked to exit (`app.exit(n)`,
/// `app.restart()` — which uses `RESTART_EXIT_CODE`); those have already
/// stopped the session, so preventing them would cancel our own exit and
/// leave a hidden process running. `None` is the OS asking (⌘Q, dock Quit,
/// last window gone): route that through `quit_now`.
#[cfg(desktop)]
fn exit_decision(code: Option<i32>) -> ExitAction {
    match code {
        Some(_) => ExitAction::Allow,
        None => ExitAction::RouteThroughQuit,
    }
}

/// The tray's Quit and the app menu's Quit vori (§2.4's "Quit from tray or
/// menu while VS Code is connected", T8). `RunEvent::ExitRequested` still
/// calls `quit_now` directly — this is only for the two named menu items,
/// which are the two places a person actually chooses to quit rather than
/// the OS asking the process to go away.
///
/// Reads `/health` for `clients.vscode` off the calling (UI) thread — the
/// same 500 ms-budgeted loopback probe `engine_health` and `session_answers`
/// use — so there's nothing here that risks freezing the window (§1 #12).
/// No supervisor state, or an unreadable `/health`, both read as "nothing to
/// confirm" and quit immediately: an unreadable health must not block the
/// one control that gets the user out (same "degrade, never kill work on
/// missing data" rule T8's idle predicate follows).
#[cfg(desktop)]
fn quit_with_confirm<R: Runtime>(app: &AppHandle<R>) {
    let port = match app.try_state::<supervisor::Supervisor>() {
        Some(sup) => sup.port(),
        None => {
            quit_now(app);
            return;
        }
    };
    let vscode_clients = supervisor::idle_health(port)
        .map(|h| h.clients_vscode)
        .unwrap_or(0);
    if !idle::quit_needs_confirm(vscode_clients) {
        quit_now(app);
        return;
    }
    use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};
    let app = app.clone();
    app.dialog()
        .message(idle::quit_confirm_message(vscode_clients))
        .title("Quit Ginu")
        .buttons(MessageDialogButtons::OkCancel)
        .show(move |confirmed| {
            if confirmed {
                quit_now(&app);
            }
        });
}

/// Start (or attach to) the session off the UI thread, publishing every
/// transition as `vori://supervisor` so the loading screen can follow it.
#[cfg(desktop)]
fn start_session_async(sup: supervisor::Supervisor) {
    std::thread::spawn(move || {
        // The failure is already on the status object the supervisor
        // published; there is nothing to do with the Err here but not panic.
        let _ = sup.attach_or_spawn();
    });
}

/// Create the audio window if it is not already there, and only in the
/// production build. Idempotent, because three things now ask for it: the
/// launch path when the agreement is already accepted, `accept_agreement`, and
/// `arm_audio` defending itself against being called first.
#[cfg(desktop)]
fn ensure_audio_window<R: Runtime>(app: &AppHandle<R>) {
    if app.config().identifier != PRODUCTION_IDENTIFIER {
        return;
    }
    if app.get_webview_window(AUDIO_WINDOW_LABEL).is_some() {
        return;
    }
    if let Err(e) = spawn_audio_window(app) {
        shell_log(&format!("Ginu: failed to create the audio window: {e}"));
    }
}

/// Has anyone asked for the microphone this launch?
///
/// The heartbeat supervisor destroys and rebuilds the audio window whenever it
/// wedges, and a rebuilt page that waited only for `vori://audio-arm` would
/// wait forever — the arm event was emitted before it existed. So the arming
/// is a *latch*, not just an event: the page asks `audio_armed` as it loads and
/// starts itself if the answer is yes, which is also race-free at first launch
/// in a way "emit into a window that may not have registered its listener yet"
/// is not.
#[cfg(desktop)]
static AUDIO_ARMED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// Ask the audio page to acquire the microphone (§7.1, ON-10).
///
/// The audio page no longer calls `start()` on load; it waits to be armed.
/// That is what moves the macOS permission dialog from "app launch, before
/// anything has been agreed to" to "the first time the user asks to talk".
/// Called by the page on the first *Start conversation*, and by the shell at
/// launch for someone whose first run is already behind them — the grant, once
/// given, is reused rather than re-asked.
#[cfg(desktop)]
fn arm_audio_now<R: Runtime>(app: &AppHandle<R>) {
    ensure_audio_window(app);
    AUDIO_ARMED.store(true, std::sync::atomic::Ordering::SeqCst);
    let _ = app.emit_to(
        tauri::EventTarget::webview_window(AUDIO_WINDOW_LABEL),
        "vori://audio-arm",
        (),
    );
}

/// **Must stay `async fn`** for the same reason as `accept_agreement` above:
/// it reaches `arm_audio_now` → `ensure_audio_window` →
/// `WebviewWindowBuilder::build`, which is the call Tauri's docs say must
/// not run inline on a synchronous command's thread on Windows.
#[cfg(desktop)]
#[tauri::command]
async fn arm_audio(app: AppHandle) {
    arm_audio_now(&app);
}

/// Read by the audio page on load. See `AUDIO_ARMED`.
#[cfg(desktop)]
#[tauri::command]
fn audio_armed() -> bool {
    AUDIO_ARMED.load(std::sync::atomic::Ordering::SeqCst)
}

// ---------------------------------------------------------------------------
// Headless launch (VS Code design §2.2–§2.4, T5)
// ---------------------------------------------------------------------------

/// Whether the main window has been shown at any point this run.
///
/// A headless launch's window starts hidden (`tauri.conf.json`'s
/// `visible: false`, so nothing flashes on screen before this decides
/// otherwise) and stays that way until something reveals it: a non-headless
/// relaunch, the tray's Show, or the agreement gate forcing it open on a
/// machine that never finished setup. Once true it stays true for the rest
/// of the process — §2.4's headless idle-exit (T8) only ever applies to a
/// window that was *never* shown.
#[cfg(desktop)]
static WINDOW_SHOWN: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// See `WINDOW_SHOWN`. `pub(crate)` because T8's idle-exit loop (below)
/// reads it on every poll; nothing outside this crate ever will.
#[cfg(desktop)]
pub(crate) fn window_ever_shown() -> bool {
    WINDOW_SHOWN.load(std::sync::atomic::Ordering::SeqCst)
}

/// The one door through which the main window is revealed. Every caller —
/// the single-instance relaunch, the tray's Show, the launch-time decision
/// below — goes through here, so `WINDOW_SHOWN` and the Dock icon (A5) can
/// never disagree with what's actually on screen.
#[cfg(desktop)]
fn show_main_window<R: Runtime>(app: &AppHandle<R>) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.set_focus();
    }
    // A5: no Dock icon while headless and never shown; once shown, back to
    // a normal app for the rest of this run — there's no path from Regular
    // back to Accessory once a window has been on screen.
    #[cfg(target_os = "macos")]
    {
        let _ = app.set_activation_policy(tauri::ActivationPolicy::Regular);
    }
    WINDOW_SHOWN.store(true, std::sync::atomic::Ordering::SeqCst);
}

/// §2.4's headless idle-exit, T8. Spawned once, only for a headless launch
/// that has passed the agreement gate (the only launch shape where
/// `window_ever_shown()` can still be false by the time this runs — see the
/// call site). Polls `/health` every `IDLE_POLL_INTERVAL`, feeds the reading
/// and the real clock to `IdleTimer::tick`, and quits once it reports true.
///
/// Never stops itself early on `window_ever_shown()` going true: `is_idle`
/// already reads that as "never idle" forever after, so an extra exit path
/// here would just be a second place that decision could disagree with the
/// timer's own. The loop only ends by finding 15 idle minutes, or by the
/// process quitting some other way first.
#[cfg(desktop)]
fn spawn_idle_exit_loop<R: Runtime>(app: AppHandle<R>, sup: supervisor::Supervisor) {
    std::thread::spawn(move || {
        let mut timer = idle::IdleTimer::new();
        loop {
            std::thread::sleep(IDLE_POLL_INTERVAL);
            let health = supervisor::idle_health(sup.port());
            let shown = window_ever_shown();
            if timer.tick(health, shown, Instant::now()) {
                shell_log(
                    "Ginu: 15 minutes idle with no VS Code, lane or dreamer activity; quitting the never-shown headless app",
                );
                quit_now(&app);
                return;
            }
        }
    });
}

/// What `run/app.json` (§2.2 #1) should point the extension at: the `.app`
/// bundle on macOS, since `open -a` takes a bundle and not the Mach-O binary
/// inside it, and the executable itself everywhere else, where there is no
/// such distinction.
#[cfg(desktop)]
fn app_launch_path() -> std::path::PathBuf {
    let exe = std::env::current_exe().unwrap_or_else(|_| std::path::PathBuf::from("ginu"));
    #[cfg(target_os = "macos")]
    {
        if let Some(bundle) = move_to_applications::bundle_dir(&exe) {
            return bundle;
        }
    }
    exe
}

/// System Settings › Privacy & Security › Microphone (§7.2).
///
/// A denied microphone is not recoverable from inside the app: macOS will not
/// re-prompt once the answer is no, so without this the named state is a dead
/// end and the instruction is "go and find this pane yourself".
///
/// The URI is a constant in this function. It takes no argument and the page
/// supplies nothing — a command that opened a page-supplied string would be
/// the shell plugin `capabilities/main.json` deliberately does not have,
/// wearing a different name. Windows and Linux get their own URIs from
/// platform-independence (§11.5); this is the Mac's.
#[cfg(desktop)]
#[tauri::command]
fn open_privacy_settings() -> Result<(), String> {
    #[cfg(target_os = "macos")]
    {
        std::process::Command::new("open")
            .arg("x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone")
            .spawn()
            .map(|_| ())
            .map_err(|e| format!("could not open System Settings: {e}"))
    }
    #[cfg(not(target_os = "macos"))]
    {
        Err("opening the microphone privacy settings is macOS-only in this build".to_string())
    }
}

/// The URI schemes `open_editor_uri` will hand to the OS: the editors that
/// register a `<scheme>://file/<path>` handler (VS Code design §5). A fixed
/// list, not "anything that is not http" — the page supplies the string, so
/// this is the whole of what keeps the command from being a general opener.
#[cfg(desktop)]
const EDITOR_SCHEMES: &[&str] = &["vscode", "vscode-insiders", "cursor", "vscodium", "windsurf"];

/// The two targets an allowed scheme may name: a folder (`file/<path>`), and
/// vori's own extension's tab link (`ginu.ginu/open?tab=<id>`, T20).
#[cfg(desktop)]
const EDITOR_FILE: &str = "file/";
#[cfg(desktop)]
const EDITOR_TAB: &str = "ginu.ginu/open?tab=";

/// Is this a URI `open_editor_uri` may open? `<allowed scheme>://file/<path>`
/// or `<allowed scheme>://ginu.ginu/open?tab=<id>`, with no control
/// character anywhere. `https:`, `file:`,
/// `javascript:` and every other scheme are refused, as is an allowed scheme
/// pointed at anything but `file/` (an extension-host URI such as
/// `vscode://vendor.ext/…` would run another extension's handler).
#[cfg(desktop)]
fn editor_uri_allowed(uri: &str) -> bool {
    if uri.len() > 4096 || uri.chars().any(|c| c.is_control()) {
        return false;
    }
    let Some((scheme, rest)) = uri.split_once("://") else {
        return false;
    };
    EDITOR_SCHEMES.contains(&scheme)
        && [EDITOR_FILE, EDITOR_TAB]
            .iter()
            .any(|head| rest.starts_with(head) && rest.len() > head.len())
}

/// Bring the user's editor to the front on a folder (VS Code design §5).
/// Opening a folder an editor already has open focuses its window.
///
/// Named, and narrow: the page supplies a string, so the string is checked
/// against `editor_uri_allowed` before anything runs, and it is passed as one
/// argument to the platform opener — never through a shell — so there is no
/// command line for it to become. This is not the shell plugin
/// `capabilities/main.json` deliberately does not have.
#[cfg(desktop)]
#[tauri::command]
fn open_editor_uri(uri: String) -> Result<(), String> {
    if !editor_uri_allowed(&uri) {
        return Err("that is not an editor link Ginu will open".to_string());
    }
    #[cfg(target_os = "macos")]
    let mut cmd = std::process::Command::new("open");
    #[cfg(target_os = "windows")]
    let mut cmd = {
        let mut c = std::process::Command::new("rundll32");
        c.arg("url.dll,FileProtocolHandler");
        c
    };
    #[cfg(all(desktop, not(any(target_os = "macos", target_os = "windows"))))]
    let mut cmd = std::process::Command::new("xdg-open");
    cmd.arg(&uri)
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("could not open the editor: {e}"))
}

/// Is this a link `open_external_url` may open? A real parse, then `http` or
/// `https` and nothing else — `file:`, `javascript:`, `data:`, the editor
/// schemes and every custom scheme are refused. Returns the parser's
/// normalised serialisation, which is what gets handed to the OS (never the
/// raw string the page supplied).
#[cfg(desktop)]
fn external_url_allowed(raw: &str) -> Option<String> {
    if raw.len() > 4096 || raw.chars().any(|c| c.is_control()) {
        return None;
    }
    let url = url::Url::parse(raw).ok()?;
    if !matches!(url.scheme(), "http" | "https") || url.host_str().is_none() {
        return None;
    }
    Some(url.into())
}

/// Open an `http(s)` link in the OS default browser. WKWebView drops
/// `target=_blank` navigations, so the page routes external link clicks here.
///
/// Same shape as `open_editor_uri`: one argument, checked by
/// `external_url_allowed` first, passed as a single argument to the platform
/// opener — never through a shell.
#[cfg(desktop)]
#[tauri::command]
fn open_external_url(url: String) -> Result<(), String> {
    let Some(url) = external_url_allowed(&url) else {
        return Err("that is not a web link Ginu will open".to_string());
    };
    #[cfg(target_os = "macos")]
    let mut cmd = std::process::Command::new("open");
    #[cfg(target_os = "windows")]
    let mut cmd = {
        let mut c = std::process::Command::new("rundll32");
        c.arg("url.dll,FileProtocolHandler");
        c
    };
    #[cfg(all(desktop, not(any(target_os = "macos", target_os = "windows"))))]
    let mut cmd = std::process::Command::new("xdg-open");
    cmd.arg(&url)
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("could not open the browser: {e}"))
}

/// The tail of `session.log`, read by the shell (§3.6).
///
/// The live session serves its own log over the state socket, which is the
/// path the log sheet normally takes. This one exists for the case that
/// actually needs it: the session is *down*, so there is no socket to ask, and
/// the reason it is down is the thing the user is trying to read. Without it a
/// failed start is only diagnosable from a terminal, which is the assumption
/// this whole phase exists to remove.
#[cfg(desktop)]
#[tauri::command]
fn session_log_tail(lines: Option<usize>) -> Vec<String> {
    supervisor::log_tail(&firstrun::home(), lines.unwrap_or(200).min(2000))
}

/// Settings › Engine › Restart session (§3.6, §11.2). Refused by name on a
/// session the shell did not start.
///
/// Audited against the Windows `accept_agreement` deadlock (see its doc
/// comment): this command never calls `ensure_audio_window` or
/// `spawn_audio_window` — it only stops/spawns the session process, already
/// off-thread via `std::thread::spawn` below — so it stays sync.
#[cfg(desktop)]
#[tauri::command]
fn restart_session(sup: tauri::State<'_, supervisor::Supervisor>) -> Result<(), String> {
    if sup.attached_external() {
        return Err("this session was started from a terminal; restart it there".to_string());
    }
    let sup = sup.inner().clone();
    // Same reason `accept_agreement` does not block: stop plus spawn plus poll
    // can take a minute, and the window must stay alive and rendering the
    // whole time. The page follows `vori://supervisor`.
    std::thread::spawn(move || {
        let _ = sup.restart_session();
    });
    Ok(())
}

/// Home's **Turn on voice** banner (VS Code design §2.3, T35): shown when
/// `/health` reports `local_audio: false` and this shell owns the child.
/// Starts audio inside the running engine (`supervisor::start_local_audio`,
/// `POST /local-audio`) — no restart, so live lanes and every client keep
/// going. On success the headless pair is dropped from `extra_env` so a
/// crash respawn comes back with voice on, and the audio window is created
/// and armed the way a normal launch does. On refusal the engine's reason
/// comes back as the error and nothing here changes: it stays headless.
///
/// Replaced T7's restart. **Must stay `async fn`**, for the same reason as
/// `accept_agreement`: it reaches `arm_audio_now` → `ensure_audio_window` →
/// `WebviewWindowBuilder::build`. The engine call blocks for seconds (it
/// may measure the room), so it runs on the blocking pool, never on the
/// IPC thread; the page awaits the answer and spins the button meanwhile.
#[cfg(desktop)]
#[tauri::command]
async fn turn_on_voice(app: AppHandle, sup: tauri::State<'_, supervisor::Supervisor>) -> Result<String, String> {
    let sup = sup.inner().clone();
    let port = sup.port();
    let why = tauri::async_runtime::spawn_blocking(move || supervisor::start_local_audio(port))
        .await
        .map_err(|e| format!("turning voice on failed: {e}"))??;
    if !sup.attached_external() {
        let _ = sup.set_extra_env(headless::voice_restart_env(&sup.extra_env()));
    }
    arm_audio_now(&app);
    Ok(why)
}

/// Home's **Turn on voice** banner (VS Code design §2.5): `/health`'s
/// `local_audio`/`lanes_live`, probed from Rust rather than fetched by the
/// page. Under the Tauri webview the page's origin is `tauri://localhost`
/// and the engine sends no `Access-Control-Allow-Origin` on `/health`
/// (`vori/state/server.py`), so a direct `fetch` from the page is blocked
/// cross-origin before it ever reaches the port — silently, since the
/// promise never resolves rather than rejecting with something to catch.
/// `supervisor::engine_health` already degrades any failure (wrong
/// identity, no answer, a field of the unexpected type) to both fields
/// `None`, so this command has nothing left to catch either; it is `Result`-
/// free the same way `session_log_tail` is.
#[cfg(desktop)]
#[tauri::command]
fn engine_health(sup: tauri::State<'_, supervisor::Supervisor>) -> supervisor::EngineHealth {
    supervisor::engine_health(sup.port())
}

/// The engine's key for this launch, for the page to open its socket with
/// (`vori-web/src/connection/launchKey.ts`). Empty when there is none yet.
#[cfg(desktop)]
#[tauri::command]
fn launch_key() -> String {
    supervisor::launch_key(&firstrun::home()).unwrap_or_default()
}

/// The global mute shortcut's modifiers, chosen per platform.
///
/// macOS keeps Cmd+Shift+M. On Windows and Linux SUPER is the Windows/Super
/// key, and Win+Shift+M is reserved by Windows itself — registering it
/// fails, which is exactly what panicked the shell at launch before this was
/// split by platform (see the setup hook below). Takes `os` rather than
/// reading `cfg!`/`std::env::consts::OS` itself so both branches are
/// testable from one host.
#[cfg(desktop)]
fn mute_shortcut_modifiers(os: &str) -> Modifiers {
    if os == "macos" {
        Modifiers::SUPER | Modifiers::SHIFT
    } else {
        Modifiers::CONTROL | Modifiers::SHIFT
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let builder = tauri::Builder::default();

    #[cfg(desktop)]
    let builder = builder
        // The page's whole door into the shell. Named commands and nothing
        // else: `capabilities/main.json`'s "nothing shell-execute" posture
        // holds because none of these takes a command line — the supervisor
        // decides what runs, and the page can only ask it to.
        .invoke_handler(tauri::generate_handler![
            first_run_state,
            app_version,
            accept_agreement,
            decline_agreement,
            arm_audio,
            audio_armed,
            open_privacy_settings,
            session_log_tail,
            restart_session,
            turn_on_voice,
            engine_health,
            launch_key,
            open_editor_uri,
            open_external_url,
        ])
        .plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
            // Second launch: surface the existing window, unless that launch
            // was itself `--headless` (§2.2, T5) — a second probe from the
            // extension while a headless engine is already up must not pop
            // a window nobody asked for.
            if headless::should_show_on_relaunch(headless::intent_from_args(&args)) {
                show_main_window(app);
            }
        }))
        .plugin(tauri_plugin_deep_link::init())
        // §19.6 decision 6: the native message dialogs (About, Check for
        // Update) and the folder picker onboarding's import step needs. Two
        // permissions in capabilities/main.json, and no more.
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .setup(|app| {
            // updates-and-distribution §5.1: the only code that verifies an
            // update's minisign signature. Registered here rather than in the
            // chain above because its config can legitimately be absent — a
            // dev build has no `plugins.updater` block, and the public key
            // that fills it is a separate, operator-gated step (phase 6). A
            // plugin that fails to initialise must not take the shell down
            // with it; `app.updater()` then answers with an error, which
            // becomes `stage: "failed"` in words on the settings group. It
            // fails closed: no key, no install.
            if let Err(e) = app.handle().plugin(tauri_plugin_updater::Builder::new().build()) {
                shell_log(&format!("Ginu: the updater is not configured in this build ({e})"));
            }
            // The page's two update events (§5.1). Wired before anything can
            // emit them — the page is not loaded yet at this point.
            updates::wire(app.handle());

            // app-owns D12/step 13: closing `main` hides it instead of
            // destroying it — the window (and the session behind it) keeps
            // running. Verified absent before this change (no
            // `on_window_event`/`CloseRequested` anywhere in this crate);
            // built here rather than assumed, since design.md §3.2 treats
            // it as already landed.
            if let Some(main_win) = app.get_webview_window("main") {
                let handle_for_hide = main_win.clone();
                main_win.on_window_event(move |event| {
                    if let WindowEvent::CloseRequested { api, .. } = event {
                        api.prevent_close();
                        let _ = handle_for_hide.hide();
                    }
                });
            }

            // A DMG-mounted or Gatekeeper-translocated copy is read-only or
            // thrown away on reboot, so the updater's in-place bundle rewrite
            // (quit_now, above) can never land on it. Checked once, here, on
            // every production launch — before the audio window or the
            // session exist, so `stop_session_for_exit` below almost always
            // has nothing to stop. `.show()` is non-blocking (see show_about);
            // if it races a session start anyway, the callback still stops it
            // before relaunching, same as any other quit path.
            #[cfg(target_os = "macos")]
            if app.config().identifier == PRODUCTION_IDENTIFIER {
                if let Ok(exe) = std::env::current_exe() {
                    if let Some(bundle) = move_to_applications::bundle_dir(&exe) {
                        let home = std::env::var_os("HOME").map(std::path::PathBuf::from);
                        let needs_move = home
                            .map(|home| move_to_applications::needs_move(&bundle, &home))
                            .unwrap_or(false);
                        if needs_move {
                            use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};
                            let app_handle = app.handle().clone();
                            app.dialog()
                                .message(
                                    "Ginu works best — and can only install updates — from your \
                                     Applications folder.",
                                )
                                .title("Move to Applications?")
                                .buttons(MessageDialogButtons::OkCancelCustom(
                                    "Move to Applications".into(),
                                    "Not Now".into(),
                                ))
                                .show(move |confirmed| {
                                    if !confirmed {
                                        return;
                                    }
                                    stop_session_for_exit(&app_handle);
                                    match move_to_applications::move_and_relaunch(&bundle) {
                                        Ok(()) => app_handle.exit(0),
                                        // Distinct from every other failure: nothing
                                        // was touched, and "couldn't move" would
                                        // wrongly suggest something went wrong rather
                                        // than that the move was correctly refused.
                                        Err(move_to_applications::MoveError::WouldDowngrade {
                                            installed,
                                            running,
                                        }) => {
                                            app_handle
                                                .dialog()
                                                .message(format!(
                                                    "Ginu {installed} is already installed in \
                                                     Applications, which is newer than the {running} \
                                                     copy you just launched. Nothing was moved."
                                                ))
                                                .title("A newer version is already installed")
                                                .show(|_| {});
                                        }
                                        Err(e) => shell_log(&format!(
                                            "Ginu: couldn't move to Applications: {e}"
                                        )),
                                    }
                                });
                        }
                    }
                }
            }

            // Headless launch (§2.2–§2.3, T5): decided once, up front, from
            // this process's own argv — `--headless`, or (Windows/Linux,
            // where opening a `vori://` link re-execs the binary with the
            // URL as a CLI argument) an embedded `ginu://start?headless=1` —
            // plus, on macOS, whatever URL this process was actually opened
            // with (argv never carries it there; the deep-link plugin does).
            // Everything below the supervisor's `Config` reads this same
            // value, so the window, the Dock icon and the engine's env can
            // never disagree about which launch this was.
            let launch_args: Vec<String> = std::env::args().collect();
            let mut launch_intent = headless::intent_from_args(&launch_args);
            #[cfg(target_os = "macos")]
            {
                if let Ok(Some(urls)) = app.deep_link().get_current() {
                    if urls
                        .iter()
                        .any(|u| headless::parse_deep_link(u.as_str()).is_some_and(|i| i.headless))
                    {
                        launch_intent.headless = true;
                    }
                }
            }
            let headless = launch_intent.headless;
            if headless {
                // A5: no Dock icon until the window is first shown. Set
                // before anything below can touch the window, so there is
                // nothing to flash.
                #[cfg(target_os = "macos")]
                {
                    let _ = app
                        .handle()
                        .set_activation_policy(tauri::ActivationPolicy::Accessory);
                }
            }

            // `run/app.json` (§2.2 #1): `{path, version}`, written on every
            // launch, headless or not. Its absence is also how the extension
            // tells "vori was never set up here" from "set up, just not
            // running right now" (§6.1) — so unlike `run/engine.json` (T4,
            // tied to one process's life) this file is never removed on
            // exit. Degrade, never crash: a home that can't be written to
            // must not stop the app from starting.
            let app_record = headless::AppJson {
                path: app_launch_path().to_string_lossy().into_owned(),
                version: app.package_info().version.to_string(),
            };
            if let Err(e) = headless::write_app_json(&firstrun::home(), &app_record) {
                shell_log(&format!("Ginu: could not write run/app.json: {e}"));
            }

            // The session supervisor (onboarding design §3; app-owns D1).
            // Managed state, so the three gate commands and the menu reach
            // the same instance.
            let sup = supervisor::Supervisor::new({
                let handle = app.handle().clone();
                let resource_dir = app
                    .path()
                    .resource_dir()
                    .unwrap_or_else(|_| std::path::PathBuf::from("."));
                // Linux only: the packaged AppImage carries the Python
                // runtime at `usr/share/vori/runtime`
                // (`scripts/runtime_tree.py`'s `LINUX_RUNTIME_APPDIR_PATH`),
                // not wherever `resource_dir()` points — Tauri's own Linux
                // implementation hard-codes `usr/lib/vori`
                // (`resource_dir_from` in `tauri-utils`), which is one of
                // the two directories linuxdeploy's automatic dependency
                // walk scans and is exactly why the runtime moved out of
                // it (see the buildspec's own comment on this). AppImage's
                // `AppRun` always sets `APPDIR` before exec'ing the real
                // binary — the same variable `resource_dir()` itself reads
                // for its own Linux answer — so this is no less reliable
                // than the path it replaces.
                //
                // The `.deb` has no AppRun, so `APPDIR` is unset there; the
                // package installs the same tree at `/usr/share/vori/runtime`
                // (`tauri_resources_overlay`'s `bundle.linux.deb.files`).
                // Used only when that interpreter is really on disk, so a
                // developer run keeps Tauri's own answer.
                #[cfg(target_os = "linux")]
                let resource_dir = std::env::var_os("APPDIR")
                    .map(|appdir| std::path::PathBuf::from(appdir).join("usr/share/vori"))
                    .or_else(|| {
                        let installed = std::path::PathBuf::from("/usr/share/vori");
                        installed
                            .join("runtime/bin/python3")
                            .exists()
                            .then_some(installed)
                    })
                    .unwrap_or(resource_dir);
                let mut cfg = supervisor::Config::new(
                    firstrun::home(),
                    // On macOS this is <bundle>/Contents/Resources; in a dev
                    // run it is the crate directory, where no bundled runtime
                    // exists — which is exactly why `runtime.json` is the
                    // second candidate and not an afterthought.
                    resource_dir,
                );
                cfg.extra_env = Mutex::new(
                    headless::env_plan(launch_intent)
                        .into_iter()
                        .map(|(k, v)| (k.to_string(), v.to_string()))
                        .collect(),
                );
                cfg.emit = Box::new(move |status| {
                    let _ = handle.emit("vori://supervisor", status);
                });
                cfg
            });
            app.manage(sup.clone());

            // What happens at launch depends entirely on the record. Before
            // the gate is accepted the shell creates nothing, starts nothing
            // and asks for no permission: the page renders the gate out of
            // the bundle, and that is the whole of the app (§2.1, ON-1).
            let record = firstrun::load().ok().flatten();
            let shipped = firstrun::shipped_legal();
            let accepted = match (&record, &shipped) {
                (Some(rec), Some(legal)) => rec.accepted() && firstrun::matches_shipped(rec, legal),
                _ => false,
            };
            let completed = record.as_ref().map(|r| r.completed()).unwrap_or(false);

            // §2.3: the window waits for the gate regardless of `headless` —
            // a machine that never finished setup can't run headless at all
            // (§2.2), and showing the gate is the one thing that still has
            // to happen even on a launch that asked for `--headless`.
            if !accepted || !headless {
                show_main_window(app.handle());
            }

            // browser-audio design.md §3.1/§3.4, Step 4a: the hidden audio
            // window, outliving every reload of `main`. `no_ears`-style
            // opt-outs don't exist at this layer — the window exists whether
            // or not a session ever attaches to it (design.md §7.2: an
            // unattached client is "no local audio", not "no window").
            // Production only (see PRODUCTION_IDENTIFIER above) — the
            // soak/rig/leak/spike research builds define their own single
            // window and must not get a second one spawned underneath it.
            //
            // It is no longer created unconditionally at setup. onboarding
            // §7.1: creating it here is what reached `getUserMedia` at app
            // launch, and therefore the macOS permission dialog, before the
            // user had been shown anything at all. Now it waits for the gate.
            if app.config().identifier == PRODUCTION_IDENTIFIER {
                if accepted {
                    // §2.3: headless is audio off, full stop — no audio
                    // window at all, so there is nothing for the macOS mic
                    // indicator to light for someone who only opened an
                    // editor (§2.3's own reasoning against "idle" instead).
                    if !headless {
                        ensure_audio_window(app.handle());
                        // A returning user's microphone is warm without a click;
                        // the grant, once given, is simply reused. Someone still
                        // inside first run is not armed — the page asks, when they
                        // press Start conversation.
                        if completed {
                            arm_audio_now(app.handle());
                        }
                    } else {
                        // §2.4, T8: only a headless launch that made it past
                        // the gate can ever be the "never-shown headless app"
                        // the idle-exit condition is about — `!accepted`
                        // already showed the window above, which makes
                        // `window_ever_shown()` true and the predicate false
                        // forever, so starting this loop for that case would
                        // just poll `/health` for a condition that can never
                        // fire.
                        spawn_idle_exit_loop(app.handle().clone(), sup.clone());
                    }
                    start_session_async(sup.clone());
                }

                // The heartbeat supervisor (design.md §3.4): the audio page
                // emits `vori://audio-alive` every two seconds
                // (audio/main.ts); if none has arrived for
                // AUDIO_HEARTBEAT_TIMEOUT, the window's WebContent process
                // is assumed wedged or dead and gets destroyed and rebuilt
                // from scratch. The heartbeat is a page-liveness signal,
                // not an audio-readiness one — the page starts it
                // immediately on load, before the socket or the microphone
                // resolve, specifically so a slow or pending macOS TCC
                // permission dialog (observed up to 509s) never reads
                // as a dead page here. If that coupling is ever loosened,
                // this timeout and the TCC prompt's real latency will
                // collide. Scoped inside the production check above: it
                // would otherwise recreate the audio window itself on its
                // first tick, since it never sees a heartbeat in a build
                // that never spawned the window to begin with.
                let last_heartbeat = Arc::new(Mutex::new(Instant::now()));
                {
                    let last_heartbeat = last_heartbeat.clone();
                    app.listen_any("vori://audio-alive", move |_event| {
                        *last_heartbeat.lock().unwrap() = Instant::now();
                    });
                }
                {
                    let last_heartbeat = last_heartbeat.clone();
                    let handle = app.handle().clone();
                    std::thread::spawn(move || loop {
                        std::thread::sleep(AUDIO_HEARTBEAT_POLL);
                        // It supervises a window; it does not conjure one.
                        // Before the gate is accepted there is deliberately no
                        // audio window, and a supervisor that rebuilt it
                        // anyway would put the microphone dialog back in front
                        // of the agreement eight seconds after launch — the
                        // exact failure §7.1 exists to remove.
                        let win = match handle.get_webview_window(AUDIO_WINDOW_LABEL) {
                            Some(win) => win,
                            None => {
                                *last_heartbeat.lock().unwrap() = Instant::now();
                                continue;
                            }
                        };
                        let elapsed = last_heartbeat.lock().unwrap().elapsed();
                        if elapsed < AUDIO_HEARTBEAT_TIMEOUT {
                            continue;
                        }
                        let _ = win.destroy();
                        if let Err(e) = spawn_audio_window(&handle) {
                            shell_log(&format!("Ginu: failed to recreate the audio window: {e}"));
                        }
                        *last_heartbeat.lock().unwrap() = Instant::now();
                    });
                }
            }

            // The application menu (onboarding §11.1). On macOS this becomes
            // the menu under the app's name; on Windows and Linux Tauri puts
            // the same items in the window, which is ON-35 for free.
            //
            // Left propagating with `?`, unlike the tray and the global
            // shortcut below. `menu::build` only calls `MenuItem::with_id`
            // and `Submenu::with_items`, which fail on OS menu-subsystem
            // errors, not on anything environment-specific to Windows or
            // Linux the way a missing tray host or a taken hotkey are — and
            // on Windows/Linux this in-window menu is the one place Restart
            // and Quit live when there is no tray host to fall back to
            // (§11.1, ON-41). A silently absent menu bar is worse than a
            // loud crash here: there is no equivalent surface to degrade to.
            app.set_menu(menu::build(app.handle())?)?;
            app.on_menu_event(|app, event| {
                menu::dispatch(
                    app,
                    &event,
                    show_about,
                    show_update_check,
                    menu_restart,
                    quit_with_confirm,
                );
            });

            // The session's version, for About. The page is the only party
            // that sees the hello frame, so it tells us; see SESSION_VERSION.
            let for_version = app.handle().clone();
            app.listen_any("vori://session-version", move |event| {
                let version = event.payload().trim_matches('"').to_string();
                if let Ok(mut slot) = SESSION_VERSION.lock() {
                    *slot = version;
                }
                // The first sign a page and a session are both there: the one
                // moment the session's `updates` slice can be told what this
                // shell actually holds (a stale `ready`, or a failed install
                // from the last run).
                updates::reconcile(&for_version);
            });

            // tray: the face, Show, Restart session and Quit (§11.1, ON-41 —
            // on Linux without a tray host the in-window menu carries all
            // three). Both session items route through the same supervisor
            // functions the menu uses. (Voice-state-reactive tray icon needs
            // state IPC from the page, recorded as pass-two.)
            //
            // Genuinely optional, unlike `app.set_menu` above: not every
            // Linux session runs a tray host (no StatusNotifierItem service
            // is normal on minimal window managers and headless/CI
            // sessions), and `TrayIconBuilder::build` fails outright there.
            // The comment above already says the in-window menu carries the
            // same three actions in that case, so a missing tray is logged
            // and skipped rather than taking the whole shell down with it.
            // Missing is not always an `Err`: `libappindicator-sys` *panics*
            // when it cannot dlopen the indicator library or the host's
            // copy fails to resolve a symbol (proven on a clean Ubuntu
            // 24.04, exit
            // 101 with no window). `catch_unwind` turns that into the same
            // logged "no tray" outcome.
            let tray = match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| -> tauri::Result<_> {
                let show = MenuItem::with_id(app, "show", "Show Ginu", true, None::<&str>)?;
                let tray_restart =
                    MenuItem::with_id(app, "restart", "Restart session", true, None::<&str>)?;
                let quit = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
                let menu = Menu::with_items(app, &[&show, &tray_restart, &quit])?;
                TrayIconBuilder::new()
                    .icon(tray_icon("listening")
                        .unwrap_or_else(|| app.default_window_icon().unwrap().clone()))
                    .menu(&menu)
                    .on_menu_event(|app, event| match event.id.as_ref() {
                        "show" => show_main_window(app),
                        "restart" => menu_restart(app),
                        "quit" => quit_with_confirm(app),
                        _ => {}
                    })
                    .build(app)
            })) {
                Ok(Ok(tray)) => Some(tray),
                Ok(Err(e)) => {
                    shell_log(&format!(
                        "Ginu: no tray icon on this system ({e}); Show/Restart/Quit stay in the window menu"
                    ));
                    None
                }
                Err(_) => {
                    shell_log(
                        "Ginu: no tray icon on this system (the indicator library panicked); Show/Restart/Quit stay in the window menu",
                    );
                    None
                }
            };

            // voice state → tray icon (page-side emit in vori-web main.tsx)
            app.listen_any("vori://activity", move |event| {
                let activity = event.payload().trim_matches('"').to_string();
                if let (Some(tray), Some(icon)) = (&tray, tray_icon(&activity)) {
                    let _ = tray.set_icon(Some(icon));
                }
                // Second reader of the same signal (§5.2): a BACKGROUND
                // update fetch waits for a session that has been quiet for
                // 30 s, so it never begins in the middle of a sentence. A
                // fetch somebody pressed for does not wait.
                updates::note_activity(&activity);
            });

            // global mute: Cmd+Shift+M on macOS, Ctrl+Shift+M on Windows and
            // Linux (mute_shortcut_modifiers) — the page dispatches
            // mic_mute through the same act door as every other surface.
            //
            // Registration is genuinely optional, and proven to fail on
            // Windows: SUPER there is the Windows key, and Win+Shift+M is
            // reserved by the OS, so the old unconditional `?` turned that
            // failure into a silent panic before the window ever showed
            // (windows_subsystem hides stderr) — captured on a real Windows
            // Server 2022 box as exit code 101. The mute button in
            // VoiceBar.tsx already reaches the same act without the
            // shortcut, so a failed registration is logged and the shell
            // keeps going.
            let mute = Shortcut::new(
                Some(mute_shortcut_modifiers(std::env::consts::OS)),
                Code::KeyM,
            );
            let handle = app.handle().clone();
            if let Err(e) = app
                .global_shortcut()
                .on_shortcut(mute, move |_app, _sc, event| {
                    if event.state() == ShortcutState::Pressed {
                        let _ = handle.emit("vori://toggle-mute", ());
                    }
                })
            {
                shell_log(&format!(
                    "Ginu: global mute shortcut not registered ({e}); mute is still reachable from the window"
                ));
            }

            Ok(())
        });

    // ON-37, §3.3: the last chance to stop the session before the process
    // goes. `quit_now` is the one path out and it is idempotent, so every
    // other route (menu, tray, ⌘Q) reaching here a second time is a no-op —
    // but an exit nobody routed, and there is always one, still tears the
    // session down instead of orphaning it.
    //
    // `prevent_exit()` matters now that `quit_now` finishes on a spawned
    // thread (G14): without it, Tauri's own default `ExitRequested` handling
    // proceeds the moment this closure returns — before the engine has even
    // been asked to stop — and races `quit_now`'s background thread to tear
    // the process down first. `quit_now` calls `app.exit(0)` itself once the
    // engine is actually down, so nothing is left un-exited by holding this
    // open.
    #[cfg(desktop)]
    {
        let app = match builder.build(tauri::generate_context!()) {
            Ok(app) => app,
            // §1 #10, G12: this used to be `.expect(...)`, which panics with
            // no dialog — on a release Windows build (`windows_subsystem =
            // "windows"`, main.rs) that leaves no console either, so a
            // missing or broken WebView2 runtime made the app appear to do
            // nothing at all when launched. No window ever exists on this
            // path to show `session_log_tail` through, which is why this
            // goes to a native message box instead.
            Err(e) => fatal_setup_failure(&format!(
                "Ginu's window could not be created: {e}\n\nThis usually means the system's \
                 WebView runtime is missing or broken (WebView2 on Windows, WebKitGTK on Linux)."
            )),
        };
        app.run(|app, event| handle_run_event(app, event, quit_now));
    }

    #[cfg(not(desktop))]
    builder
        .run(tauri::generate_context!())
        .expect("error while running Ginu desktop shell");
}

#[cfg(all(test, desktop))]
mod tests {
    use super::*;

    #[test]
    fn app_requested_exit_is_neither_prevented_nor_rerouted() {
        let (mut prevented, mut quit) = (false, false);
        on_exit_requested(Some(0), || prevented = true, || quit = true);
        assert!(!prevented && !quit, "an exit the app asked for must go through");
    }

    #[test]
    fn os_requested_exit_is_prevented_and_rerouted() {
        let (mut prevented, mut quit) = (false, false);
        on_exit_requested(None, || prevented = true, || quit = true);
        assert!(prevented && quit);
    }

    /// The real callback, fed a real `ExitRequested` by the mock runtime:
    /// destroying its last window raises one with `code: None`, an OS-style
    /// exit. Drives `handle_run_event`, not just `exit_decision`. The mock's
    /// event loop only ends on an un-prevented exit, and ours is prevented,
    /// so it runs on a thread that is left behind.
    #[test]
    fn the_run_callback_hands_an_os_exit_to_quit() {
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let app = tauri::test::mock_app();
            tauri::WebviewWindowBuilder::new(
                &app,
                "main",
                tauri::WebviewUrl::App("index.html".into()),
            )
            .build()
            .unwrap();
            app.run(move |h, ev| {
                if matches!(ev, tauri::RunEvent::Ready) {
                    // Closing before the loop runs is applied silently; from
                    // inside it, the last window going raises `ExitRequested`.
                    h.get_webview_window("main").unwrap().close().unwrap();
                }
                handle_run_event(h, ev, |_| {
                    let _ = tx.send(());
                });
            });
        });
        assert!(
            rx.recv_timeout(std::time::Duration::from_secs(5)).is_ok(),
            "ExitRequested(None) never reached quit"
        );
    }

    #[test]
    fn a_hung_teardown_is_cut_off_at_the_deadline() {
        use std::sync::atomic::{AtomicBool, Ordering};
        use std::sync::Arc;
        let hard = Arc::new(AtomicBool::new(false));
        let h = hard.clone();
        drive_quit(
            std::time::Duration::from_millis(200),
            |_| {},
            || std::thread::sleep(std::time::Duration::from_secs(30)),
            || {},
            move || h.store(true, Ordering::SeqCst),
        );
        std::thread::sleep(std::time::Duration::from_millis(900));
        assert!(hard.load(Ordering::SeqCst), "watchdog never forced the exit");
    }

    #[test]
    fn a_panicking_teardown_still_exits() {
        use std::sync::atomic::{AtomicBool, Ordering};
        use std::sync::Arc;
        let exited = Arc::new(AtomicBool::new(false));
        let e = exited.clone();
        drive_quit(
            std::time::Duration::from_secs(60),
            |_| {},
            || panic!("install_staged blew up"),
            move || e.store(true, Ordering::SeqCst),
            || {},
        );
        std::thread::sleep(std::time::Duration::from_millis(500));
        assert!(exited.load(Ordering::SeqCst), "exit skipped after a panic");
    }

    #[test]
    fn os_initiated_exit_is_routed_through_quit() {
        assert_eq!(exit_decision(None), ExitAction::RouteThroughQuit);
    }

    #[test]
    fn app_requested_exit_is_allowed() {
        assert_eq!(exit_decision(Some(0)), ExitAction::Allow);
    }

    #[test]
    fn restart_exit_code_is_allowed() {
        assert_eq!(
            exit_decision(Some(tauri::RESTART_EXIT_CODE)),
            ExitAction::Allow
        );
    }

    #[test]
    fn open_editor_uri_takes_editor_file_links_and_nothing_else() {
        for ok in [
            "vscode://file/Users/me/proj",
            "vscode-insiders://file/home/me/proj?windowId=_blank",
            "cursor://file/C:/Users/me/proj",
            "vscode://ginu.ginu/open?tab=vscode-proj-2",
        ] {
            assert!(editor_uri_allowed(ok), "{ok}");
        }
        for bad in [
            "https://example.com/",
            "http://file/etc/passwd",
            "file:///etc/passwd",
            // the right shape under a wrong scheme: only the allowlist stops these
            "https://file/etc/passwd",
            "file://file/etc/passwd",
            "javascript://file/x",
            "vscode-evil://file/x",
            "javascript:alert(1)",
            "vscode://vendor.ext/run",
            "vscode://file/",
            "vscode://ginu.ginu/open?tab=",
            "vscode://ginu.ginu/other",
            "vscode:file/x",
            "VSCODE://file/x",
            "vscode://file/x\nhttps://evil",
            "",
        ] {
            assert!(!editor_uri_allowed(bad), "{bad}");
        }
        assert!(open_editor_uri("https://example.com/".into()).is_err());
        assert!(open_editor_uri("file:///etc/hosts".into()).is_err());
    }

    #[test]
    fn open_external_url_takes_http_and_https_and_nothing_else() {
        for ok in ["http://example.com/", "https://example.com/a?b=c#d", "HTTPS://Example.com"] {
            assert!(external_url_allowed(ok).is_some(), "{ok}");
        }
        for bad in [
            "file:///etc/passwd",
            "javascript:alert(1)",
            "data:text/html,<script>1</script>",
            "vscode://file/Users/me",
            "myapp://thing",
            "mailto:a@b.c",
            "ftp://example.com/",
            "https:",
            "https://",
            "example.com",
            "/relative",
            "https://example.com/\nx",
            "",
        ] {
            assert!(external_url_allowed(bad).is_none(), "{bad}");
        }
        assert!(open_external_url("file:///etc/hosts".into()).is_err());
        assert!(open_external_url("javascript:alert(1)".into()).is_err());
    }

    #[test]
    fn about_shows_one_version_until_the_two_disagree() {
        assert_eq!(about_line("0.1.0", ""), "Ginu 0.1.0");
        assert_eq!(about_line("0.1.0", "0.1.0"), "Ginu 0.1.0");
        // Never reconciled by guesswork (§11.3, R §1.7): if the shell has
        // been updated and the session has not, that is a fact about the
        // machine and the dialog is where it becomes visible.
        assert_eq!(about_line("0.2.0", "0.1.0"), "Ginu 0.2.0 · session 0.1.0");
    }

    #[test]
    fn mute_shortcut_is_per_platform() {
        assert_eq!(
            mute_shortcut_modifiers("macos"),
            Modifiers::SUPER | Modifiers::SHIFT
        );
        // Not SUPER (the Windows key) on Windows or Linux: Win+Shift+M is
        // reserved by Windows, and registering SUPER there is what
        // panicked the shell on a real Windows Server 2022 box (exit code
        // 101).
        assert_eq!(
            mute_shortcut_modifiers("windows"),
            Modifiers::CONTROL | Modifiers::SHIFT
        );
        assert_eq!(
            mute_shortcut_modifiers("linux"),
            Modifiers::CONTROL | Modifiers::SHIFT
        );
    }
}
