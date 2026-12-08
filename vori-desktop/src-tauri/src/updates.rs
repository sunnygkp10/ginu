//! Fetching and applying an update (updates-and-distribution §5.1, §5.2, §8).
//!
//! This file began as a seam: onboarding owned the menu item, the dialog and
//! the signature, and left the body for updates-and-distribution to fill. This
//! is that body. `Verdict`, `Unavailable` and `dialog_body` are unchanged and
//! still onboarding's — they are what the native "Check for Update…" item shows
//! when there is no page to answer.
//!
//! ## The shape, and why it is this shape
//!
//! **The shell has no socket to the session.** The supervisor starts a child
//! process and probes a port; that is the whole of their relationship. So the
//! page is the bridge in both directions, and every arrow here is an event:
//!
//! ```text
//!   page  --vori://update-fetch{version,background}-->  this file
//!   this file  --vori://update-stage{stage,error}-->    page --> update_stage act
//!   page  --vori://update-restart-->                    this file
//!   menu  --vori://check-for-update-->                  page --> update_check act
//! ```
//!
//! **Consent has already happened by the time a fetch event arrives.** The
//! `update_fetch` act on the Python side is the consent boundary (§4.5): it
//! checks the version against the one actually on offer and refuses in words if
//! it disagrees. Nothing here re-litigates that — but it does check one thing
//! the act cannot, which is that the version the updater endpoint is *now*
//! offering is still the one that was agreed to. A manifest that moved between
//! the click and the request is a refusal, not a silent upgrade to something
//! else.
//!
//! **Only the plugin verifies.** The minisign signature is checked inside
//! `Update::download`, against the public key embedded in the bundle (§8). A
//! bad or absent signature is an error out of `download`, which becomes
//! `stage: "failed"` with the reason in words. It is never retried
//! automatically and never falls back to an unverified install.
//!
//! **The swap happens on the way out and nowhere else** (§5.1, D5; FR-10). A
//! process whose executable pages are replaced underneath it keeps the old
//! inode alive, but any later page-in that fails code-signature validation is a
//! kill, not an error. So a downloaded update sits in memory as bytes and is
//! installed by `install_staged`, which only `quit_now` and the update-restart
//! path call. If the app is killed or crashes first, the staged bytes go with
//! the process and the next consent re-downloads: bandwidth, not correctness.
//!
//! **Nothing here runs on the session's threads** (§5.2, NFR Performance). The
//! download is an async task on Tauri's own runtime, in the shell process. It
//! cannot touch the microphone thread, because the microphone thread is in a
//! different process.

use std::fmt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter, Listener, Runtime};
use tauri_plugin_updater::{Update, UpdaterExt};

// ---------------------------------------------------------------------------
// The events (their other half is vori-web/src/app/desktop.ts)
// ---------------------------------------------------------------------------

/// Page → here. A consented fetch.
pub const EVENT_FETCH: &str = "vori://update-fetch";
/// Here → page, on its way to the `update_stage` act.
pub const EVENT_STAGE: &str = "vori://update-stage";
/// Page → here. **Restart now**: stop the session, install, relaunch.
pub const EVENT_RESTART: &str = "vori://update-restart";
/// Menu → page, on its way to the `update_check` act.
pub const EVENT_CHECK: &str = "vori://check-for-update";

/// How long the session must have been quiet before a *background* fetch
/// starts (§5.2). A deliberate press does not wait — the person is looking at
/// the button — but an automatic one must not begin in the middle of a
/// sentence.
pub const BACKGROUND_IDLE: Duration = Duration::from_secs(30);

/// How often the waiting fetch looks again. Two seconds against a 30 s gate:
/// fifteen wakeups at most, and nothing is racing anything.
const IDLE_POLL: Duration = Duration::from_secs(2);

// ---------------------------------------------------------------------------
// Onboarding's half: the native dialog, for when there is no page
// ---------------------------------------------------------------------------

/// What a check answers with. Onboarding's shape, kept as it was.
#[derive(Clone, Debug, PartialEq, Eq)]
#[allow(dead_code)] // the session owns the real check; these are the dialog's
pub enum Verdict {
    UpToDate { version: String },
    Available { version: String, notes_url: String },
}

/// A check that could not be performed. Not a failed check — an absent one.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Unavailable(pub String);

impl fmt::Display for Unavailable {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

pub const UNAVAILABLE: &str = "Update checking is not available in this build";

/// Still a refusal, and deliberately so.
///
/// The real check lives in the session (`vori/updates/check.py`) because it is
/// the half that knows the current version, owns the cache and writes the
/// slice. The shell cannot perform it; what it can do is *ask* — which is what
/// `EVENT_CHECK` is for, and what the menu item now emits when a page is there
/// to hear it. This function is what is left for the case where no page is
/// loaded, and ON-38's rule governs it: a fabricated "up to date" is worse than
/// an honest "not available", because somebody told they are current stops
/// looking.
pub fn check() -> Result<Verdict, Unavailable> {
    Err(Unavailable(UNAVAILABLE.to_string()))
}

/// The line the dialog shows, version included so a bug report can name the
/// build it came from without the reporter having to find it.
pub fn dialog_body(app_version: &str) -> String {
    match check() {
        Err(Unavailable(why)) => format!("{why}.\n\nYou are running Ginu {app_version}."),
        Ok(Verdict::UpToDate { version }) => format!("Ginu {version} is the latest version."),
        Ok(Verdict::Available { version, notes_url }) => {
            format!("Ginu {version} is available.\n\n{notes_url}")
        }
    }
}

// ---------------------------------------------------------------------------
// The wire format
// ---------------------------------------------------------------------------

#[derive(Debug, Default, Deserialize)]
struct FetchRequest {
    #[serde(default)]
    version: String,
    /// True only for the automatic path (`auto_update` on). It is the one bit
    /// that decides whether this fetch waits for a quiet session.
    #[serde(default)]
    background: bool,
}

#[derive(Clone, Serialize)]
struct StageEvent {
    stage: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<String>,
}

fn say_stage<R: Runtime>(app: &AppHandle<R>, stage: &'static str, error: Option<String>) {
    // Emitted rather than returned: the slice is the one place a stage is
    // rendered from, and it is written by the pen that owns it on the Python
    // side. A failure to emit leaves the page on its last state, which is
    // the honest one — this is the only report, so there is nothing to
    // reconcile it against.
    let _ = app.emit(EVENT_STAGE, StageEvent { stage, error });
}

/// A plugin error, shortened to something a settings row can hold. The
/// updater's own wording is kept — it is the only party that knows whether a
/// signature failed to verify or a socket died — but it is capped, because
/// `stage_error` is rendered as one line.
fn reason(e: impl fmt::Display) -> String {
    let text = e.to_string();
    let flat = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if flat.chars().count() <= 160 {
        flat
    } else {
        flat.chars().take(157).collect::<String>() + "…"
    }
}

// ---------------------------------------------------------------------------
// What is staged, and how idle the session is
// ---------------------------------------------------------------------------

struct Staged {
    update: Update,
    bytes: Vec<u8>,
}

static STAGED: Mutex<Option<Staged>> = Mutex::new(None);

/// When the session last became idle, or `None` while it is busy.
static IDLE_SINCE: Mutex<Option<Instant>> = Mutex::new(None);

/// The page already emits `vori://activity` for the tray's face; this is the
/// second reader of the same signal. `listening` is the resting state — not
/// hearing, not thinking, not speaking — and it is the only one that counts as
/// quiet. `muted` is deliberately NOT idle: a muted session can still be
/// working, and the microphone being closed says nothing about the CPU.
pub fn note_activity(activity: &str) {
    let mut slot = IDLE_SINCE.lock().unwrap_or_else(|e| e.into_inner());
    match activity {
        "listening" => {
            if slot.is_none() {
                *slot = Some(Instant::now());
            }
        }
        _ => *slot = None,
    }
}

/// How long the session has been continuously quiet. Zero while it is busy.
pub fn idle_for() -> Duration {
    IDLE_SINCE
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .map(|t| t.elapsed())
        .unwrap_or_default()
}

/// The version currently staged and ready to install, if any.
pub fn staged_version() -> Option<String> {
    STAGED
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .as_ref()
        .map(|s| s.update.version.clone())
}

/// Install whatever is staged. **Only ever called on the way out** — from
/// `quit_now`, and from the update-restart path just before it relaunches.
///
/// Returns false when there was nothing staged, or when the install itself
/// failed. A failure cannot be reported to a page (there is no longer one to
/// report to), so it goes to `shell.log` — a Finder launch sends stderr to
/// `/dev/null` — and into `updates/install-failed.json`, which the relaunched
/// app reads and shows in Settings › Updates (see `reconcile`).
pub fn install_staged() -> bool {
    let staged = STAGED.lock().unwrap_or_else(|e| e.into_inner()).take();
    match staged {
        None => false,
        Some(s) => {
            let result = s.update.install(&s.bytes);
            finish_install(
                &s.update.version,
                result,
                &crate::firstrun::home(),
                &crate::shell_log,
                &crate::firstrun::now_iso(),
            )
        }
    }
}

/// What an install attempt leaves behind: a log line either way, and on
/// failure the record the next launch shows.
fn finish_install(
    version: &str,
    result: Result<(), impl std::error::Error + 'static>,
    home: &Path,
    log: &dyn Fn(&str),
    now: &str,
) -> bool {
    match result {
        Ok(()) => {
            log(&format!("Ginu: update {version} installed"));
            clear_failure(home);
            true
        }
        Err(e) => {
            let detail = error_chain(&e);
            log(&format!("Ginu: the staged update {version} would not install: {detail}"));
            write_failure(home, &InstallFailure { version: version.into(), error: detail, at: now.into() });
            false
        }
    }
}

/// An error and everything under it. `tar`'s Display is only its description;
/// the cause that matters ("Operation not permitted") sits in `source()`.
fn error_chain(e: &(dyn std::error::Error + 'static)) -> String {
    let mut out = e.to_string();
    let mut cur = e.source();
    while let Some(c) = cur {
        out.push_str(": ");
        out.push_str(&c.to_string());
        cur = c.source();
    }
    out
}

/// `~/.vori/updates/install-failed.json`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
struct InstallFailure {
    version: String,
    error: String,
    at: String,
}

fn failure_path(home: &Path) -> PathBuf {
    home.join("updates").join("install-failed.json")
}

fn write_failure(home: &Path, f: &InstallFailure) {
    let path = failure_path(home);
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    if let Ok(json) = serde_json::to_string(f) {
        let _ = std::fs::write(&path, json);
    }
}

fn read_failure(home: &Path) -> Option<InstallFailure> {
    serde_json::from_str(&std::fs::read_to_string(failure_path(home)).ok()?).ok()
}

fn clear_failure(home: &Path) {
    let _ = std::fs::remove_file(failure_path(home));
}

/// `a` is at least `b`, comparing dotted numbers; anything unparsable counts
/// as not-at-least so a failure is never hidden by a version it can't read.
fn version_at_least(a: &str, b: &str) -> bool {
    let nums = |v: &str| -> Option<Vec<u64>> {
        v.trim_start_matches('v').split(['.', '-', '+']).take(3).map(|p| p.parse().ok()).collect()
    };
    match (nums(a), nums(b)) {
        (Some(a), Some(b)) => a >= b,
        _ => false,
    }
}

/// The stage the session's slice should be told, given what this shell holds.
/// `None` means the slice is already right (something is staged, or a fetch is
/// in flight and will report on its own).
fn reconciled_stage(
    staged: bool,
    fetching: bool,
    running: &str,
    failure: Option<&InstallFailure>,
) -> Option<(&'static str, Option<String>)> {
    if staged || fetching {
        return None;
    }
    match failure {
        Some(f) if !version_at_least(running, &f.version) => Some((
            "failed",
            Some(format!("Ginu {} couldn't be installed: {}", f.version, f.error)),
        )),
        _ => Some(("idle", None)),
    }
}

static FETCHING: AtomicBool = AtomicBool::new(false);

/// Called when a page and a session have just met (the page's
/// `session-version`). The stage lives in the session's slice and the bytes in
/// this process, so after any relaunch they can disagree: bring the slice back
/// to what is true here, and surface the last install's failure.
pub fn reconcile<R: Runtime>(app: &AppHandle<R>) {
    let home = crate::firstrun::home();
    let running = app.package_info().version.to_string();
    let failure = read_failure(&home);
    if let Some(f) = &failure {
        if version_at_least(&running, &f.version) {
            clear_failure(&home);
        }
    }
    if let Some((stage, error)) = reconciled_stage(
        staged_version().is_some(),
        FETCHING.load(Ordering::SeqCst),
        &running,
        failure.as_ref(),
    ) {
        say_stage(app, stage, error);
    }
}

// ---------------------------------------------------------------------------
// The fetch
// ---------------------------------------------------------------------------

/// Listen for the page's two events. Called once, from `setup`.
pub fn wire<R: Runtime>(app: &AppHandle<R>) {
    let for_fetch = app.clone();
    app.listen_any(EVENT_FETCH, move |event| {
        let req: FetchRequest = serde_json::from_str(event.payload()).unwrap_or_default();
        start_fetch(for_fetch.clone(), req);
    });

    let for_restart = app.clone();
    app.listen_any(EVENT_RESTART, move |_event| {
        restart_with_update(&for_restart);
    });
}

fn start_fetch<R: Runtime>(app: AppHandle<R>, req: FetchRequest) {
    if req.version.is_empty() {
        return;
    }
    if staged_version().as_deref() == Some(req.version.as_str()) {
        // Already downloaded and waiting. Saying so is better than a second
        // download of bytes that are already here.
        say_stage(&app, "ready", None);
        return;
    }

    // A thread of the shell's own, and then an async task on Tauri's runtime —
    // never the Python process that owns the audio path (§5.2). The download is
    // I/O-bound: an ~800 MB artefact is socket reads and disk writes, not CPU,
    // and it is in a different process from the microphone thread besides.
    //
    // The wait happens on the thread rather than inside the async task because
    // the only sleep available to the task would come from a tokio dependency
    // this crate does not have and does not need for one timer.
    std::thread::spawn(move || {
        if req.background {
            // The one thing `background` changes. A deliberate press gets an
            // immediate response because the person just asked for it; an
            // automatic fetch waits for a session that has been quiet for
            // BACKGROUND_IDLE, so it never begins mid-sentence.
            while idle_for() < BACKGROUND_IDLE {
                std::thread::sleep(IDLE_POLL);
            }
        }
        tauri::async_runtime::spawn(fetch_task(app, req.version));
    });
}

async fn fetch_task<R: Runtime>(app: AppHandle<R>, version: String) {
    FETCHING.store(true, Ordering::SeqCst);
    fetch_inner(&app, version).await;
    FETCHING.store(false, Ordering::SeqCst);
}

async fn fetch_inner<R: Runtime>(app: &AppHandle<R>, version: String) {
    let app = app.clone();
    {
        say_stage(&app, "fetching", None);

        let updater = match app.updater() {
            Ok(u) => u,
            Err(e) => {
                // The usual cause is a build with no `plugins.updater` block —
                // no public key, no endpoint. That is a broken release, and it
                // says so rather than looking like a dead button.
                say_stage(&app, "failed", Some(reason(e)));
                return;
            }
        };

        let found = match updater.check().await {
            Ok(Some(update)) => update,
            Ok(None) => {
                say_stage(
                    &app,
                    "failed",
                    Some("the update service no longer offers a newer version".into()),
                );
                return;
            }
            Err(e) => {
                say_stage(&app, "failed", Some(reason(e)));
                return;
            }
        };

        // The one check the consent act could not make: the endpoint's answer
        // is read *now*, and it may have moved since the version was agreed
        // to. Downloading whatever is newest instead would turn a yes to one
        // version into a yes to another.
        if found.version != version {
            say_stage(
                &app,
                "failed",
                Some(format!(
                    "the update service now offers {} — {} was what you agreed to",
                    found.version, version
                )),
            );
            return;
        }

        // `download` is where the minisign signature is verified (§8). Nothing
        // in this file inspects it, and nothing anywhere falls back to an
        // unverified install.
        match found.download(|_chunk, _total| {}, || {}).await {
            Ok(bytes) => {
                *STAGED.lock().unwrap_or_else(|e| e.into_inner()) = Some(Staged {
                    update: found,
                    bytes,
                });
                say_stage(&app, "ready", None);
            }
            Err(e) => say_stage(&app, "failed", Some(reason(e))),
        }
    }
}

/// **Restart now** (§5.1 step 3). Install, then relaunch.
///
/// `app.restart()` never returns, so `install_staged` has to happen first —
/// and the session has to be stopped before either, which is what
/// `stop_session_for_exit` does. Leaving the child alive across a relaunch
/// would orphan a process holding the vault lock and port 8765, and the new
/// instance would find the port taken by its own predecessor.
fn restart_with_update<R: Runtime>(app: &AppHandle<R>) {
    if staged_version().is_none() {
        // The bytes live in this process and nowhere else: a relaunch that
        // wasn't the update path lost them, and the page's `ready` is stale.
        // Relaunching now would bring back the same version without a word.
        let why = "the download didn't survive Ginu quitting — press Install now again";
        crate::shell_log(&format!("Ginu: Restart now with nothing staged: {why}"));
        say_stage(app, "failed", Some(why.into()));
        return;
    }
    crate::stop_session_for_exit(app);
    // On failure the record is written; the relaunched app shows it.
    install_staged();
    app.restart();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_native_dialog_never_claims_to_be_up_to_date() {
        assert_eq!(check(), Err(Unavailable(UNAVAILABLE.to_string())));
        let body = dialog_body("0.1.0");
        assert!(body.contains("not available in this build"), "{body}");
        assert!(body.contains("0.1.0"), "{body}");
        assert!(
            !body.to_lowercase().contains("up to date")
                && !body.to_lowercase().contains("latest version"),
            "a check that did not happen must never read as one that did: {body}"
        );
    }

    #[test]
    fn only_listening_counts_as_idle() {
        note_activity("speaking");
        assert_eq!(idle_for(), Duration::ZERO);
        note_activity("listening");
        assert!(idle_for() < Duration::from_secs(1));
        let first = IDLE_SINCE.lock().unwrap().unwrap();
        // A second `listening` must not restart the clock — the session has
        // been quiet the whole time, and re-arming on every repeat would mean
        // a background fetch never reached 30 s on a chatty signal.
        note_activity("listening");
        assert_eq!(IDLE_SINCE.lock().unwrap().unwrap(), first);
        // Anything else is busy, and busy is not a little bit idle.
        for busy in ["hearing", "thinking", "speaking", "muted"] {
            note_activity("listening");
            note_activity(busy);
            assert_eq!(idle_for(), Duration::ZERO, "{busy} must not read as idle");
        }
        note_activity("speaking");
    }

    #[test]
    fn a_reason_fits_on_one_line() {
        let long = "x ".repeat(400);
        let short = reason(long);
        assert!(short.chars().count() <= 160, "{}", short.chars().count());
        assert!(short.ends_with('…'));
        assert_eq!(reason("could not verify the signature"), "could not verify the signature");
        // Newlines and runs of whitespace collapse: a settings row is one line.
        assert_eq!(reason("two\n\n  lines"), "two lines");
    }

    #[test]
    fn nothing_is_staged_to_begin_with() {
        // install_staged on an empty slot is a no-op that says so, rather than
        // a panic on the one path that runs while the app is quitting.
        assert!(!install_staged());
        assert_eq!(staged_version(), None);
    }

    #[derive(Debug)]
    struct Outer(std::io::Error);
    impl fmt::Display for Outer {
        fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
            f.write_str("failed to unpack `._Ginu.app`")
        }
    }
    impl std::error::Error for Outer {
        fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
            Some(&self.0)
        }
    }

    fn scratch(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("ginu-upd-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn a_failed_install_is_logged_and_persisted_with_its_cause() {
        let home = scratch("fail");
        let lines = std::cell::RefCell::new(Vec::<String>::new());
        let log = |m: &str| lines.borrow_mut().push(m.to_string());
        let err = Outer(std::io::Error::from_raw_os_error(1));
        let ok = finish_install("0.3.3", Err(err), &home, &log, "2026-10-07T10:00:00Z");
        assert!(!ok);
        let logged = lines.borrow().join("\n");
        assert!(logged.contains("0.3.3") && logged.contains("failed to unpack"), "{logged}");
        assert!(logged.contains("not permitted"), "the source chain must be logged: {logged}");
        let rec = read_failure(&home).expect("the failure must survive the relaunch");
        assert_eq!(rec.version, "0.3.3");
        assert!(rec.error.contains("not permitted"), "{}", rec.error);
        // a later success removes the record
        let fine: Result<(), Outer> = Ok(());
        assert!(finish_install("0.3.3", fine, &home, &log, "t"));
        assert_eq!(read_failure(&home), None);
    }

    #[test]
    fn a_relaunch_shows_the_last_failure_until_the_version_arrives() {
        let f = InstallFailure { version: "0.3.3".into(), error: "boom".into(), at: "t".into() };
        let (stage, err) = reconciled_stage(false, false, "0.3.2", Some(&f)).unwrap();
        assert_eq!(stage, "failed");
        assert!(err.unwrap().contains("Ginu 0.3.3 couldn't be installed: boom"));
        // once the running app has caught up the record no longer applies
        assert_eq!(reconciled_stage(false, false, "0.3.3", Some(&f)).unwrap().0, "idle");
    }

    #[test]
    fn nothing_staged_resets_a_stale_ready_to_idle() {
        assert_eq!(reconciled_stage(false, false, "0.3.2", None), Some(("idle", None)));
        // something staged, or a fetch in flight, is already truthful
        assert_eq!(reconciled_stage(true, false, "0.3.2", None), None);
        assert_eq!(reconciled_stage(false, true, "0.3.2", None), None);
    }

    #[test]
    fn versions_compare_numerically() {
        assert!(version_at_least("0.3.10", "0.3.9"));
        assert!(!version_at_least("0.3.2", "0.3.3"));
        assert!(!version_at_least("garbage", "0.3.3"));
    }
}
