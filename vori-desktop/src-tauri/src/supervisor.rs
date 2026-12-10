//! The session supervisor (onboarding design §3, app-owns D1, which was
//! designed and never built).
//!
//! Until now nothing in this crate spawned a process. The only thing that ever
//! ran `python -m vori` was the `vm` script, which needs a `.venv` and refuses
//! without one — so the app could not start a session at all, and "launch vori"
//! meant "open a terminal first". This module is what makes the app the
//! product: it finds a Python runtime, starts the session as a direct child,
//! waits for it to answer on 8765, and owns stopping and restarting it.
//!
//! Two things it deliberately is not:
//!
//! - **Not tmux.** app-owns D14–D16 wrapped the session in a named tmux
//!   session; onboarding design §19.1 overrules that. A direct child costs the
//!   ability to attach a terminal to the session's own UI (the log file and
//!   `vm --log` replace it) and buys one code path instead of two, no session
//!   outliving Quit, and identical behaviour on a machine without tmux.
//! - **Not a shell.** The page can ask for named commands and nothing else; it
//!   can never pass a command line. `capabilities/main.json`'s "nothing
//!   shell-execute" posture is unchanged by this file.

use std::collections::VecDeque;
use std::fmt;
use std::fs;
use std::io::{Read, Write};
use std::net::{Shutdown, SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::firstrun;

/// The port the session's state server listens on. One session at a time owns
/// it, which is also how the shell recognises a session it did not start.
pub const SESSION_PORT: u16 = 8765;

/// How often `GET /` is retried while waiting for a new session, and how long
/// before giving up. Sixty seconds is not generous: a cold start loads Whisper
/// and the TTS voice before the socket answers.
pub const READY_POLL: Duration = Duration::from_millis(250);
pub const READY_TIMEOUT: Duration = Duration::from_secs(60);
/// A single probe's budget. Short, because it runs every 250 ms.
pub const PROBE_TIMEOUT: Duration = Duration::from_millis(500);
/// How long a held-but-silent port is re-probed before the shell gives up
/// and reports it (never the engine's to kill: it is not ours).
pub const ATTACH_GRACE: Duration = Duration::from_secs(20);

// ---------------------------------------------------------------------------
// Runtime resolution (§3.1)
// ---------------------------------------------------------------------------

/// Which of the two runtimes answered. Carried so the log line and the failure
/// text can say where the interpreter came from without re-deriving it.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum RuntimeSource {
    /// The relocatable tree the installer lays down inside the bundle
    /// (updates-and-distribution FR-16).
    Bundle,
    /// `~/.vori/runtime.json`, written by `python -m vori dev link` from a
    /// checkout. A Finder launch inherits no shell environment, which is why
    /// the developer path is a file and not `$VORI_PYTHON`.
    Link,
}

#[derive(Clone, Debug)]
pub struct RuntimePlan {
    pub python: PathBuf,
    pub pythonpath: Vec<PathBuf>,
    pub source: RuntimeSource,
}

/// Nothing executable at either path. Both are named in the message, because
/// "the runtime was not found" without saying where it looked is a message
/// that cannot be acted on.
#[derive(Clone, Debug)]
pub struct RuntimeNotFound {
    pub bundle: PathBuf,
    pub link: PathBuf,
}

impl fmt::Display for RuntimeNotFound {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "Ginu's runtime was not found. Looked for a bundled runtime at {} \
             and a developer link at {}. From a checkout, `python -m vori dev link` \
             writes the second.",
            self.bundle.display(),
            self.link.display()
        )
    }
}

/// Where the bundled interpreter lives, per OS (§3.1). On macOS `resource_dir`
/// is `<bundle>/Contents/Resources`; on Windows `<install>\resources`; on
/// Linux it is `<AppDir>/usr/share/vori`, which `lib.rs`'s `setup` computes
/// from `$APPDIR` rather than Tauri's own `resource_dir()` (that resolves to
/// `<AppDir>/usr/lib/vori` on Linux, one of the two directories linuxdeploy's
/// AppImage bundling walks looking for unresolved libraries — seeing them in
/// the embedded, self-contained Python runtime is what broke the Linux build,
/// twice; `scripts/runtime_tree.py`'s `tauri_resources_overlay` ships the
/// runtime outside that walk instead). So one join covers all three.
///
/// `runtime/` is a `python-build-standalone` `install_only` tree, unpacked
/// and renamed as-is by `release.py`'s `step_runtime` (§8.2) — it is
/// `bin/python3`, `lib/python3.x/site-packages/`, not one level deeper.
/// `release.py`'s own `_assert_layout` gate asserts this same path.
fn bundle_python(resource_dir: &Path) -> PathBuf {
    if cfg!(windows) {
        resource_dir.join("runtime").join("python.exe")
    } else {
        resource_dir.join("runtime").join("bin").join("python3")
    }
}

/// The bundled runtime needs no `PYTHONPATH`. `step_runtime` (`release.py`
/// §8.2/8.3) `uv pip install`s both vori and every dependency, with
/// `--python` pointed at the unpacked interpreter, so they land in that
/// interpreter's own `lib/python3.x/site-packages/` — the standard location
/// an `install_only` build finds by itself from its own executable path,
/// relative to `resource_dir` or not. There is no separate `runtime/vori`
/// source tree and no separate `runtime/site` packages directory to point at.
fn bundle_pythonpath(_resource_dir: &Path) -> Vec<PathBuf> {
    Vec::new()
}

pub fn link_path(home: &Path) -> PathBuf {
    home.join("runtime.json")
}

#[derive(Deserialize)]
struct LinkFile {
    python: String,
    #[serde(default)]
    pythonpath: serde_json::Value,
}

/// Exists, is a file, and has an execute bit. The third check is the one that
/// matters: a half-extracted bundle leaves a `python3` that is present and
/// unrunnable, and spawning it produces an `EACCES` the user cannot read.
fn is_executable(path: &Path) -> bool {
    let meta = match fs::metadata(path) {
        Ok(m) => m,
        Err(_) => return false,
    };
    if !meta.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        return meta.permissions().mode() & 0o111 != 0;
    }
    #[cfg(not(unix))]
    {
        true
    }
}

/// §3.1's order, stopping at the first that exists and is executable: the
/// bundled runtime, then the developer link, then a named refusal with no
/// spawn. Never a guess, never `python3` off `$PATH` — a Finder launch's
/// `$PATH` is not the user's, and a system Python without vori's dependencies
/// fails halfway through the boot instead of here.
pub fn resolve_runtime(resource_dir: &Path, home: &Path) -> Result<RuntimePlan, RuntimeNotFound> {
    let bundle = bundle_python(resource_dir);
    if is_executable(&bundle) {
        return Ok(RuntimePlan {
            python: bundle,
            pythonpath: bundle_pythonpath(resource_dir),
            source: RuntimeSource::Bundle,
        });
    }

    let link = link_path(home);
    if let Ok(raw) = fs::read_to_string(&link) {
        if let Ok(parsed) = serde_json::from_str::<LinkFile>(&raw) {
            let python = PathBuf::from(&parsed.python);
            if is_executable(&python) {
                return Ok(RuntimePlan {
                    python,
                    pythonpath: link_pythonpath(&parsed.pythonpath),
                    source: RuntimeSource::Link,
                });
            }
        }
    }

    Err(RuntimeNotFound { bundle, link })
}

/// `pythonpath` is written as one string by `vori dev link`, but a list is the
/// obvious thing for a future writer to reach for. Accept both rather than
/// failing over a shape nobody promised.
fn link_pythonpath(value: &serde_json::Value) -> Vec<PathBuf> {
    match value {
        serde_json::Value::String(s) if !s.is_empty() => vec![PathBuf::from(s)],
        serde_json::Value::Array(items) => items
            .iter()
            .filter_map(|v| v.as_str())
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .collect(),
        _ => Vec::new(),
    }
}

// ---------------------------------------------------------------------------
// The port (§3.2)
// ---------------------------------------------------------------------------

/// `GET /health` with a 500 ms budget, returning the parsed JSON body when
/// the response is HTTP 200 and the body parses — identity (`app == "vori"`)
/// is left to the caller, since `session_answers` and `engine_health` want
/// the same probe but check different things about the result.
///
/// Hand-rolled rather than pulling `reqwest` (and a TLS stack, and tokio) into
/// a shell that makes exactly one kind of request to exactly one loopback port.
pub(crate) fn fetch_health(port: u16) -> Option<serde_json::Value> {
    let addr: SocketAddr = format!("127.0.0.1:{port}").parse().ok()?;
    let mut stream = TcpStream::connect_timeout(&addr, PROBE_TIMEOUT).ok()?;
    let _ = stream.set_read_timeout(Some(PROBE_TIMEOUT));
    let _ = stream.set_write_timeout(Some(PROBE_TIMEOUT));
    let req =
        format!("GET /health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    stream.write_all(req.as_bytes()).ok()?;
    // Read to EOF rather than just the status line: the body is what carries
    // identity, and the fixed 500 ms read/write timeouts above bound this
    // even against a peer that never closes the connection (`read_to_end`
    // keeps whatever was read so far when it hits one).
    let mut body = Vec::new();
    let _ = stream.read_to_end(&mut body);
    let _ = stream.shutdown(Shutdown::Both);
    let text = String::from_utf8_lossy(&body);
    if !text.starts_with("HTTP/") || !text.contains(" 200") {
        return None;
    }
    let (_, json) = text.split_once("\r\n\r\n")?;
    serde_json::from_str::<serde_json::Value>(json.trim()).ok()
}

/// `true` only when a vori engine is the one answering — the body is
/// `{"app": "vori", ...}` — never for a bare 200 from something else that
/// happens to be bound to the port (design.md §2.5, T6). This used to be
/// `GET /` with no check on the body at all, which is the "known gap" named
/// in `attach_or_spawn`'s doc comment below: any program that answered 200
/// got attached to.
pub fn session_answers(port: u16) -> bool {
    fetch_health(port).is_some_and(|v| v.get("app").and_then(|a| a.as_str()) == Some("vori"))
}

/// Home's **Turn on voice** banner fields (VS Code design §2.5, T7 gap-fix).
/// `None` for both fields on any failure — a non-vori body, no answer at
/// all, a field of the wrong type — never an error the caller has to
/// handle: a dead or unrelated process on the port must read exactly like
/// "no health yet", the same contract `session_answers` already has.
#[derive(Clone, Copy, Debug, Default, Serialize)]
#[serde(rename_all = "snake_case")]
pub struct EngineHealth {
    pub local_audio: Option<bool>,
    pub lanes_live: Option<i64>,
}

/// Probes `/health` on `port` and pulls out the two fields Home's banner
/// needs. Exists because the page cannot do this itself: under the Tauri
/// webview the page's origin is `tauri://localhost` (`frontendDist` in
/// `tauri.conf.json`), the engine (`vori/state/server.py`) sends no
/// `Access-Control-Allow-Origin` on `/health`, and a browser blocks the
/// cross-origin `fetch` before it ever reaches this port — silently, so the
/// page saw a poll that never resolved rather than an error. Rust has no
/// such origin check, so it does the probe and the page calls this over IPC
/// instead (`engine_health` command, `lib.rs`).
pub fn engine_health(port: u16) -> EngineHealth {
    let body = match fetch_health(port) {
        Some(v) if v.get("app").and_then(|a| a.as_str()) == Some("vori") => v,
        _ => return EngineHealth::default(),
    };
    EngineHealth {
        local_audio: body.get("local_audio").and_then(|v| v.as_bool()),
        lanes_live: body.get("lanes_live").and_then(|v| v.as_i64()),
    }
}

/// How long **Turn on voice** waits for the engine's answer. The engine
/// bounds its own side — up to 10 s for the reprobe lock, the 20 s audio
/// startup deadline, 3 s for capture to bind — so this only has to outlast
/// that, never stand in for it.
pub const LOCAL_AUDIO_TIMEOUT: Duration = Duration::from_secs(45);

/// **Turn on voice** (VS Code design §2.3, T35): `POST /local-audio`, which
/// starts audio inside the running engine — no restart, so live lanes and
/// every connected client survive. `Ok(why)` when the engine says voice is
/// on; `Err(why)` with the engine's own reason when it refused or backed
/// off, or a plain sentence when nothing answered in a shape we know.
/// Hand-rolled like `fetch_health`, for the same reason.
pub fn start_local_audio(port: u16) -> Result<String, String> {
    post_local_audio(port, LOCAL_AUDIO_TIMEOUT)
}

/// The running engine's key for this launch (`vori/state/launch_key.py`),
/// which every private route wants. `None` when there is no engine, or one
/// too old to ask for it.
pub fn launch_key(home: &Path) -> Option<String> {
    let key = fs::read_to_string(home.join("run").join("launch-key")).ok()?;
    let key = key.trim();
    let plain = |c: char| c.is_ascii_alphanumeric() || c == '-' || c == '_';
    (!key.is_empty() && key.chars().all(plain)).then(|| key.to_string())
}

fn local_audio_request(port: u16, key: Option<&str>) -> String {
    let key = key.map(|k| format!("X-Vori-Key: {k}\r\n")).unwrap_or_default();
    format!(
        "POST /local-audio HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n{key}Content-Length: 0\r\nConnection: close\r\n\r\n"
    )
}

fn post_local_audio(port: u16, timeout: Duration) -> Result<String, String> {
    let no_answer = || "Ginu didn't answer — is it still running?".to_string();
    let addr: SocketAddr = format!("127.0.0.1:{port}").parse().map_err(|_| no_answer())?;
    let mut stream = TcpStream::connect_timeout(&addr, PROBE_TIMEOUT).map_err(|_| no_answer())?;
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(PROBE_TIMEOUT));
    let req = local_audio_request(port, launch_key(&crate::firstrun::home()).as_deref());
    stream.write_all(req.as_bytes()).map_err(|_| no_answer())?;
    let mut body = Vec::new();
    let _ = stream.read_to_end(&mut body);
    let _ = stream.shutdown(Shutdown::Both);
    let text = String::from_utf8_lossy(&body);
    let parsed = text
        .split_once("\r\n\r\n")
        .and_then(|(_, json)| serde_json::from_str::<serde_json::Value>(json.trim()).ok());
    let Some(v) = parsed else {
        return Err(if text.is_empty() {
            no_answer()
        } else {
            "this version of Ginu can't turn voice on without a restart".to_string()
        });
    };
    let why = v.get("why").and_then(|w| w.as_str()).unwrap_or("").to_string();
    match v.get("ok").and_then(|o| o.as_bool()) {
        Some(true) => Ok(why),
        _ if why.is_empty() => Err("voice didn't start".to_string()),
        _ => Err(why),
    }
}

/// Headless idle-exit's own probe (VS Code design §2.4, T8): the same
/// `/health` fetch `engine_health` uses, parsed into `idle::HealthSnapshot`
/// instead of the two fields Home's banner wants. `None` on any failure —
/// no answer, a non-vori body — which `idle::is_idle` already treats as
/// "not idle" (degrade, never kill work on missing data).
pub fn idle_health(port: u16) -> Option<crate::idle::HealthSnapshot> {
    crate::idle::parse_health(&fetch_health(port)?)
}

/// Nothing is listening *and* the port can be bound. The two are different
/// questions: a port held by a program that never answers `GET /` is the case
/// §13 calls "port 8765 is in use by another program", and spawning into it
/// produces a session that dies on bind with a traceback nobody reads.
fn port_is_free(port: u16) -> bool {
    TcpListener::bind(("127.0.0.1", port)).is_ok()
}

// ---------------------------------------------------------------------------
// The log (§3.2, §3.6)
// ---------------------------------------------------------------------------

/// `~/.vori/logs/session.log`.
///
/// Design §3.2 writes this path as `~/.vori/log/session.log`. `logs/` is what
/// `vori/storage/paths.py:30-33` already resolves and what exists on disk, so
/// the directory is the plural one and the design's singular is read as a
/// slip. Named here because `vm --log` and updates-and-distribution both have
/// to agree with it.
pub fn log_path(home: &Path) -> PathBuf {
    home.join("logs").join("session.log")
}

/// One generation kept. Rotating at spawn rather than by size means the log
/// always covers exactly the current session, which is what "the last 40 lines
/// after a failed start" needs to be true.
fn rotate_log(home: &Path) -> std::io::Result<PathBuf> {
    let path = log_path(home);
    if let Some(dir) = path.parent() {
        firstrun::ensure_dir(dir)?;
    }
    if path.exists() {
        let _ = fs::rename(&path, path.with_extension("log.1"));
    }
    Ok(path)
}

/// The last `n` lines, for the failure text. Reads the whole file: a session
/// log is thousands of lines, not gigabytes, and this runs once per failure.
///
/// Reads bytes and decodes with `from_utf8_lossy`, not `read_to_string`
/// (§1 #10, G2). `read_to_string` fails the instant it meets one invalid
/// UTF-8 byte and leaves `body` untouched — a Windows Python writing a
/// traceback in the ANSI code page, or a path like `C:\Users\José\`, turned
/// "the last 40 lines" into silently zero. `from_utf8_lossy` degrades one
/// byte to `�` instead of the whole tail to nothing.
pub fn log_tail(home: &Path, n: usize) -> Vec<String> {
    let path = log_path(home);
    let mut bytes = Vec::new();
    if let Ok(mut f) = fs::File::open(&path) {
        let _ = f.read_to_end(&mut bytes);
    }
    let body = String::from_utf8_lossy(&bytes);
    let lines: Vec<&str> = body.lines().collect();
    let start = lines.len().saturating_sub(n);
    lines[start..].iter().map(|s| s.to_string()).collect()
}

// ---------------------------------------------------------------------------
// Reading an exit status (§1 #10, G2)
// ---------------------------------------------------------------------------

/// Turns a raw exit status into words, mapping the Windows loader failures
/// and Unix termination signals the audit named instead of a signed decimal
/// nobody can look up mid-incident — `STATUS_DLL_NOT_FOUND` used to read as
/// "exit code -1073741515" over an (often empty, see `log_tail`) log.
fn exit_description(status: &ExitStatus) -> String {
    #[cfg(unix)]
    {
        use std::os::unix::process::ExitStatusExt;
        if let Some(sig) = status.signal() {
            return match signal_name(sig) {
                Some(name) => format!("killed by signal {sig} ({name})"),
                None => format!("killed by signal {sig}"),
            };
        }
    }
    match status.code() {
        Some(c) => match ntstatus_name(c as u32) {
            Some(name) => format!("exit code {c} ({name})"),
            None => format!("exit code {c}"),
        },
        None => "killed by a signal".to_string(),
    }
}

/// The Unix termination signals a session or its supervisor is plausible to
/// see. Not exhaustive by design — an unlisted signal still prints its raw
/// number in `exit_description`, just without a name next to it. Unix-only:
/// nothing on Windows produces a `signal()`, so `exit_description` never
/// calls this there.
#[cfg(unix)]
fn signal_name(sig: i32) -> Option<&'static str> {
    Some(match sig {
        1 => "SIGHUP",
        2 => "SIGINT",
        3 => "SIGQUIT",
        4 => "SIGILL",
        5 => "SIGTRAP",
        6 => "SIGABRT",
        7 => "SIGBUS",
        8 => "SIGFPE",
        9 => "SIGKILL",
        10 => "SIGUSR1",
        11 => "SIGSEGV",
        12 => "SIGUSR2",
        13 => "SIGPIPE",
        14 => "SIGALRM",
        15 => "SIGTERM",
        _ => return None,
    })
}

/// The Windows loader failures named in the audit (§1 #10). `code` is what
/// `ExitStatus::code()` returns on Windows reinterpreted as unsigned — for a
/// process the loader refused to start at all, the "exit code" Win32 reports
/// back is the NTSTATUS itself. Not gated to `cfg(windows)`: the table is
/// plain data, exercised by a test on every platform, and a Unix exit code
/// (0-255, or a negated signal number) will simply never match one of these.
fn ntstatus_name(code: u32) -> Option<&'static str> {
    Some(match code {
        0xC000_0135 => "STATUS_DLL_NOT_FOUND: a required DLL is missing",
        0xC000_007B => {
            "STATUS_INVALID_IMAGE_FORMAT: wrong architecture (a 32/64-bit or ARM/x64 mismatch)"
        }
        0xC000_0005 => "STATUS_ACCESS_VIOLATION: access violation",
        _ => return None,
    })
}

// ---------------------------------------------------------------------------
// State (§3.4)
// ---------------------------------------------------------------------------

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Stage {
    /// No accepted agreement: the page shows the gate and nothing is spawned.
    Gate,
    /// Spawned (or attaching) and not answering yet.
    Starting,
    /// `GET /` answered 200.
    Ready,
    /// See `failure`.
    Failed,
}

#[derive(Clone, Debug, Serialize)]
pub struct Failure {
    pub reason: String,
    pub log_tail: Vec<String>,
}

/// What `first_run_state` returns and what every `vori://supervisor` event
/// carries. One shape, so the page has one reader.
#[derive(Clone, Debug, Serialize)]
pub struct Status {
    pub stage: Stage,
    pub attached_external: bool,
    pub failure: Option<Failure>,
}

struct State {
    stage: Stage,
    failure: Option<Failure>,
    attached_external: bool,
    child: Option<Child>,
    /// Bumped on every deliberate stop so the monitor thread can tell "I did
    /// that" from "it died".
    stopping: bool,
    /// Unexpected exits inside the crash-loop window.
    exits: VecDeque<Instant>,
}

/// Everything the supervisor needs that a test wants to vary. Production fills
/// this once in `lib.rs`; the tests point `home` at a scratch directory, pick a
/// free port, and swap `argv` for `sleep`.
pub struct Config {
    pub home: PathBuf,
    pub resource_dir: PathBuf,
    pub port: u16,
    pub ready_timeout: Duration,
    pub ready_poll: Duration,
    /// SIGINT, then this long, then SIGKILL (§3.3).
    pub stop_grace: Duration,
    /// How long a port that is held but not (yet) answering as Ginu is
    /// re-probed before it is called "another program". A terminal engine
    /// that is busy, or mid-boot with its socket bound, can miss one
    /// 500 ms probe; failing on that single miss left the window stuck on
    /// a terminal engine it should have attached to.
    pub attach_grace: Duration,
    /// At most this many unexpected respawns inside `crash_window`.
    pub crash_limit: usize,
    pub crash_window: Duration,
    /// Test seam: when set, spawned verbatim instead of `<python> -m vori`.
    /// Never set in production — the page cannot reach it and `lib.rs` does not
    /// fill it, so the "nothing shell-execute" posture holds.
    pub argv: Option<Vec<String>>,
    /// Extra env for the child, on top of `VORI_HOME`/`PYTHON*` below —
    /// today the headless pair (`headless::env_plan`, VS Code design §2.3,
    /// T5), set on this `Config` before the first spawn. Because
    /// `Supervisor` shares one `Arc<Config>` across its whole life, every
    /// respawn `spawn_child` does afterwards — the crash-loop monitor's
    /// included — reads the same vars, with no separate "remember this for
    /// next time" plumbing.
    ///
    /// A `Mutex`, not a plain `Vec`, because it is no longer decided once:
    /// **Turn on voice** (§2.3, T35) changes it mid-life, through
    /// `Supervisor::set_extra_env`, so a respawn *after* voice was turned
    /// on in-process also gets the audio env rather than the headless pair
    /// the process launched with.
    pub extra_env: Mutex<Vec<(String, String)>>,
    /// Where `vori://supervisor` goes. A closure so the module is testable
    /// without an `AppHandle`.
    pub emit: Box<dyn Fn(Status) + Send + Sync>,
}

impl Config {
    pub fn new(home: PathBuf, resource_dir: PathBuf) -> Self {
        Self {
            home,
            resource_dir,
            port: SESSION_PORT,
            ready_timeout: READY_TIMEOUT,
            ready_poll: READY_POLL,
            stop_grace: Duration::from_secs(10),
            attach_grace: ATTACH_GRACE,
            crash_limit: 3,
            crash_window: Duration::from_secs(60),
            argv: None,
            extra_env: Mutex::new(Vec::new()),
            emit: Box::new(|_| {}),
        }
    }
}

/// The marker the session writes before a requested restart (§3.5), so a
/// restart asked for from the terminal is not counted as a crash.
pub fn restart_marker(home: &Path) -> PathBuf {
    home.join("run").join("restart-requested")
}

#[derive(Clone)]
pub struct Supervisor {
    state: Arc<Mutex<State>>,
    cfg: Arc<Config>,
}

impl Supervisor {
    pub fn new(cfg: Config) -> Self {
        Self {
            state: Arc::new(Mutex::new(State {
                // Not `Stage::Gate`: this object exists whether or not the
                // agreement is accepted, and `gate_state()` (lib.rs) is what
                // actually decides "not accepted" and forces `Gate` on that
                // path regardless of what's read here. When it IS accepted,
                // `start_session_async` calls `attach_or_spawn` — which sets
                // `Starting` as its very first line — moments after this
                // constructor returns, on a background thread. `Starting` as
                // the default closes the race where `first_run_state` is
                // invoked from the page before that thread has run: reading
                // a leftover `Gate` there flashed the terms screen on every
                // relaunch of an already-accepted install (Windows installer
                // test).
                stage: Stage::Starting,
                failure: None,
                attached_external: false,
                child: None,
                stopping: false,
                exits: VecDeque::new(),
            })),
            cfg: Arc::new(cfg),
        }
    }

    pub fn status(&self) -> Status {
        let st = self.lock();
        Status {
            stage: st.stage,
            attached_external: st.attached_external,
            failure: st.failure.clone(),
        }
    }

    pub fn attached_external(&self) -> bool {
        self.lock().attached_external
    }

    /// The port this supervisor's session lives on — `engine_health`
    /// (`lib.rs`) probes it the same way `attach_or_spawn` and
    /// `wait_ready` already do, rather than assuming `SESSION_PORT`, so a
    /// test config's free port is honoured here too.
    pub fn port(&self) -> u16 {
        self.cfg.port
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, State> {
        // A panic while holding this lock has already failed the launch; the
        // alternative is every later call panicking on the poison instead of
        // reporting the real failure.
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn publish(&self) {
        (self.cfg.emit)(self.status());
    }

    fn set_stage(&self, stage: Stage, failure: Option<Failure>) {
        {
            let mut st = self.lock();
            st.stage = stage;
            st.failure = failure;
        }
        self.publish();
    }

    fn fail(&self, reason: impl Into<String>) -> Result<(), String> {
        let reason = reason.into();
        self.set_stage(
            Stage::Failed,
            Some(Failure {
                reason: reason.clone(),
                log_tail: log_tail(&self.cfg.home, 40),
            }),
        );
        Err(reason)
    }

    // -- attach / spawn (§3.2) ---------------------------------------------

    /// The whole of §3.2, in its order:
    ///
    /// 1. a session already answering `GET /health` as `app: "vori"` is
    ///    *attached to*, not replaced — starting the app while a terminal
    ///    session runs must not produce two sessions fighting over the port
    ///    and the microphone. A 200 from something else on the port is
    ///    never an attach (§2.5, T6);
    /// 2. a port held by something that isn't answering as a vori fails by
    ///    name — this also catches the "something else on the port" case
    ///    from step 1, since that port is then not free either;
    /// 3. otherwise spawn, and poll until it answers, it exits, or 60 s
    ///    pass — an exit code 2 (this attempt lost the vault lock, or the
    ///    port itself, to another vori launched at the same moment) is
    ///    re-probed rather than failed on the spot: a vori answering
    ///    `/health` before the poll budget runs out means the race's
    ///    winner is up, and this attaches to it instead of failing
    ///    (`wait_ready`, §2.2, T6).
    ///
    /// **Known gap, not fixed here (winengine):** step 1 checks
    /// *identity* (`app: "vori"`) but not *version* — there is no check that
    /// the answering engine's version matches this build's own. That is
    /// deliberate for the case §3.2 names (a developer's terminal session
    /// may run a newer checkout than the packaged app), but it means a stale
    /// orphaned engine left over from a build that predates the per-platform
    /// process-lifetime tie below (`assign_kill_on_close_job` /
    /// `linux_spawn` / `spawn_parent_death_reaper`) would be attached to
    /// silently by a freshly updated window, carrying forward whatever bug
    /// the update was meant to fix — which is close to what actually
    /// happened on the Surface this was found on. Closing it needs a
    /// version handshake this module doesn't have today (the shell has no
    /// socket to the session beyond `GET /health`; see `updates.rs`'s
    /// module doc), so it's named here rather than silently patched over.
    pub fn attach_or_spawn(&self) -> Result<(), String> {
        self.set_stage(Stage::Starting, None);

        if session_answers(self.cfg.port) || self.wait_for_held_port() {
            // Visible in the same place a spawn's own runtime choice is
            // logged (`spawn_child`) — attaching used to leave no trace at
            // all, which is exactly what made the Surface field bug hard to
            // tell apart from a normal launch after the fact.
            eprintln!(
                "Ginu: attaching to a session already answering on {} instead of starting one",
                self.cfg.port
            );
            {
                let mut st = self.lock();
                st.attached_external = true;
                st.child = None;
            }
            self.set_stage(Stage::Ready, None);
            return Ok(());
        }

        if !port_is_free(self.cfg.port) {
            return self.fail(format!(
                "port {} is in use by another program (nothing answered as Ginu for {} s)",
                self.cfg.port,
                self.cfg.attach_grace.as_secs()
            ));
        }

        self.lock().attached_external = false;
        self.spawn_and_wait()
    }

    /// The port is held but did not answer as Ginu on the first probe. Poll
    /// it for `attach_grace` — a busy or still-booting terminal engine
    /// answers on a later try — and return `true` the moment a Ginu answers.
    /// Returns `false` at once when the port is actually free (nothing to
    /// wait for: spawn), and after the grace when it stays silent. Never
    /// touches the process holding the port.
    fn wait_for_held_port(&self) -> bool {
        let deadline = Instant::now() + self.cfg.attach_grace;
        while !port_is_free(self.cfg.port) {
            if session_answers(self.cfg.port) {
                return true;
            }
            if Instant::now() >= deadline {
                return false;
            }
            std::thread::sleep(self.cfg.ready_poll);
        }
        false
    }

    fn spawn_and_wait(&self) -> Result<(), String> {
        let child = match self.spawn_child() {
            Ok(c) => c,
            Err(e) => return self.fail(e),
        };
        self.lock().child = Some(child);
        self.set_stage(Stage::Starting, None);

        match self.wait_ready() {
            Ok(lost_race) => {
                if lost_race {
                    // This attempt's own child already exited (code 2) and
                    // it was a *different* vori that answered — there is
                    // nothing of ours left to monitor or own, so this is an
                    // attach, not a spawn that succeeded (§2.2, T6).
                    self.kill_child();
                    self.lock().attached_external = true;
                } else {
                    self.start_monitor();
                }
                self.set_stage(Stage::Ready, None);
                Ok(())
            }
            Err(reason) => {
                // The child either exited or never answered; either way it must
                // not be left running to hold the port against the next try.
                self.kill_child();
                self.fail(reason)
            }
        }
    }

    fn spawn_child(&self) -> Result<Child, String> {
        let log = rotate_log(&self.cfg.home)
            .map_err(|e| format!("Ginu can't write to {}: {e}", self.cfg.home.display()))?;
        let out = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&log)
            .map_err(|e| format!("Ginu can't write to {}: {e}", log.display()))?;
        let err = out
            .try_clone()
            .map_err(|e| format!("Ginu can't write to {}: {e}", log.display()))?;

        let mut cmd = match &self.cfg.argv {
            Some(argv) if !argv.is_empty() => {
                let mut c = Command::new(&argv[0]);
                c.args(&argv[1..]);
                c
            }
            _ => {
                let plan = resolve_runtime(&self.cfg.resource_dir, &self.cfg.home)
                    .map_err(|e| e.to_string())?;
                // Which runtime answered is the first thing anyone debugging a
                // failed start wants to know, and it is not recoverable from
                // the session's own log.
                eprintln!(
                    "Ginu: starting the session with the {:?} runtime at {}",
                    plan.source,
                    plan.python.display()
                );
                let mut c = Command::new(&plan.python);
                c.args(["-m", "vori"]);
                if !plan.pythonpath.is_empty() {
                    let joined = std::env::join_paths(&plan.pythonpath)
                        .map_err(|e| format!("bad runtime module path: {e}"))?;
                    c.env("PYTHONPATH", joined);
                }
                c
            }
        };

        // VORI_HOME is set explicitly rather than left to inherit (§3.1
        // used to say "inherited if it was set for the app"; G14 changes
        // that): Python's `Path.home()` and this process's own
        // `firstrun::user_home()` can each reach a different answer from
        // HOME vs USERPROFILE on Windows (see that function's doc comment),
        // so the shell now tells the child exactly which home it already
        // decided on, closing the gap outright instead of hoping the two
        // resolutions agree. `storage/paths.py` already treats VORI_HOME as
        // authoritative when set.
        //
        // PYTHONUTF8/PYTHONUNBUFFERED/PYTHONFAULTHANDLER (§1 #10, G2): a
        // Windows console defaults Python's stdio to the ANSI code page, so
        // a traceback through a non-ASCII path silently corrupts
        // `session.log`; PYTHONUTF8 forces UTF-8 regardless. PYTHONUNBUFFERED
        // keeps a crash's last lines from sitting in a pipe buffer the
        // process never got to flush. PYTHONFAULTHANDLER dumps a Python
        // traceback for a native crash (PortAudio, ctranslate2) that would
        // otherwise leave nothing but an exit code.
        cmd.env("VORI_HOME", firstrun::home())
            .env("PYTHONUTF8", "1")
            .env("PYTHONUNBUFFERED", "1")
            .env("PYTHONFAULTHANDLER", "1");

        // Headless env (T5), or whatever else a future launch decision adds
        // here — applied on every spawn, including a crash-loop respawn,
        // because it lives on the shared `Config` rather than being passed
        // in fresh each time. Locked fresh on every spawn rather than
        // cloned once at `Config` construction, so `set_extra_env`
        // (T35) changing it mid-life is picked up by the very next spawn,
        // this one included.
        for (key, value) in self.cfg.extra_env.lock().unwrap().iter() {
            cmd.env(key, value);
        }

        // `cwd = $HOME`: the session resolves a project directory from `-C`,
        // and inheriting the app bundle's cwd would make a bare launch talk
        // about /Applications. Shares `firstrun::user_home()`'s resolution
        // rather than a second copy of it, so the two can't drift apart the
        // way HOME/USERPROFILE already did (G14).
        cmd.current_dir(firstrun::user_home())
            .stdin(Stdio::null())
            .stdout(Stdio::from(out))
            .stderr(Stdio::from(err));

        // Without this the child opens its own console — visibly, titled
        // after python.exe — because CreateProcess gives every console
        // subsystem executable one unless told not to. The app has no
        // console of its own to inherit, so there is nothing to attach to
        // and nothing this loses: stdout/stderr are already redirected to
        // the session log above, not to a console this removes.
        hide_console(&mut cmd);

        // The engine leads its own process group, so the hard-kill path can
        // signal the whole group and take its workers (and their shells)
        // with it instead of orphaning them. SIGINT still goes to the engine
        // pid alone, so the polite path is unchanged. Windows gets the same
        // reach from `taskkill /T` and the Job Object below.
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            cmd.process_group(0);
        }

        // Tie the engine's life to this process's, so it cannot survive this
        // process dying — a clean exit already goes through `stop()`'s
        // SIGINT/SIGKILL, but a crash or an external kill of the shell
        // itself (Task Manager, `taskkill`, an install script) bypasses
        // that entirely, and none of the three platforms do this by
        // default. Field bug (winengine): a Windows 11 ARM64
        // Surface where an install script's `taskkill /IM ginu-desktop.exe`
        // killed the window but left the engine running, holding the
        // runtime tree's DLLs locked against the installer that followed.
        // See `assign_kill_on_close_job` (Windows), `linux_spawn::spawn`
        // (Linux) and `spawn_parent_death_reaper` (macOS) for what each
        // platform's own mechanism is and is not.
        #[cfg(target_os = "linux")]
        let child = linux_spawn::spawn(cmd).map_err(|e| format!("Ginu could not start: {e}"))?;
        #[cfg(not(target_os = "linux"))]
        let child = cmd.spawn().map_err(|e| format!("Ginu could not start: {e}"))?;

        #[cfg(windows)]
        assign_kill_on_close_job(&child);
        #[cfg(target_os = "macos")]
        spawn_parent_death_reaper(std::process::id(), child.id());

        Ok(child)
    }

    /// Poll `/health` until a vori answers, the child exits, or the budget
    /// runs out. Checking the child every tick is what turns "no answer
    /// after 60 s" into "exited with code 2" for the common failures — a
    /// held vault lock, a missing dependency — which is the difference
    /// between a diagnosable failure and a shrug.
    ///
    /// `Ok(true)` means the vori that ended up answering was *not* this
    /// attempt's own child: the child already exited with code 2 (the vault
    /// lock's, or the port's own, "someone beat you to it" refusal) and a
    /// different vori — the race's winner — is the one on `/health` (§2.2,
    /// T6). `Ok(false)` is the ordinary case, where the spawned child itself
    /// came up. Any other exit code fails immediately, same as before —
    /// only a 2 is a plausible race, and re-probing a real crash would just
    /// delay reporting it.
    fn wait_ready(&self) -> Result<bool, String> {
        let deadline = Instant::now() + self.cfg.ready_timeout;
        let mut lost_race: Option<ExitStatus> = None;
        loop {
            if lost_race.is_none() {
                if let Some(status) = self.child_exit() {
                    if status.code() == Some(2) {
                        lost_race = Some(status);
                    } else {
                        return Err(format!(
                            "Ginu could not start ({})",
                            exit_description(&status)
                        ));
                    }
                }
            }
            if session_answers(self.cfg.port) {
                return Ok(lost_race.is_some());
            }
            if Instant::now() >= deadline {
                return Err(match &lost_race {
                    Some(status) => {
                        format!("Ginu could not start ({})", exit_description(status))
                    }
                    None => format!(
                        "no answer on {} after {} s",
                        self.cfg.port,
                        self.cfg.ready_timeout.as_secs()
                    ),
                });
            }
            std::thread::sleep(self.cfg.ready_poll);
        }
    }

    /// `Some(status)` when the child has exited; `None` while it runs or when
    /// there is no child.
    fn child_exit(&self) -> Option<ExitStatus> {
        let mut st = self.lock();
        let child = st.child.as_mut()?;
        match child.try_wait() {
            Ok(Some(status)) => Some(status),
            _ => None,
        }
    }

    // -- stop, restart, quit, crash (§3.3) ---------------------------------

    /// SIGINT, up to `stop_grace`, then SIGKILL.
    ///
    /// SIGINT rather than SIGTERM because that is the signal the session
    /// already handles: `run()` catches `KeyboardInterrupt` and calls
    /// `shutdown()`, and no `signal.signal` handler exists anywhere under
    /// `vori/`. The vault lock is an `flock` the kernel releases on exit, so
    /// even the SIGKILL path leaves nothing held (ON-37).
    pub fn stop(&self) {
        let pid = {
            let mut st = self.lock();
            st.stopping = true;
            match st.child.as_ref() {
                Some(c) => c.id(),
                None => {
                    st.stopping = false;
                    return;
                }
            }
        };

        interrupt(pid);

        let deadline = Instant::now() + self.cfg.stop_grace;
        loop {
            if self.child_exit().is_some() {
                break;
            }
            if Instant::now() >= deadline {
                self.kill_child();
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }

        let mut st = self.lock();
        if let Some(mut child) = st.child.take() {
            let _ = child.wait();
        }
        st.stopping = false;
    }

    fn kill_child(&self) {
        let mut st = self.lock();
        if let Some(child) = st.child.as_mut() {
            kill_tree(child);
            let _ = child.wait();
        }
        st.child = None;
    }

    /// The quit watchdog's last resort: take down the engine we spawned,
    /// and everything under it, without waiting for `stop_grace`. A no-op
    /// when there is no owned child, so an engine started from a terminal
    /// (attached, never spawned by us) is never touched.
    pub fn hard_kill(&self) {
        self.kill_child();
    }

    /// Stop and start again, with the window untouched throughout: the page
    /// sees the socket drop, shows the loading screen, and dismisses it on the
    /// next hello. The audio window is not touched either — it holds the
    /// microphone, not the session.
    ///
    /// Refused on an attached session, because the shell does not own a process
    /// it did not spawn and cannot promise to bring it back.
    pub fn restart_session(&self) -> Result<(), String> {
        if self.lock().attached_external {
            return Err(
                "this session was started from a terminal; restart it there".to_string(),
            );
        }
        self.stop();
        self.set_stage(Stage::Starting, None);
        self.spawn_and_wait()
    }

    /// The child's current extra env, for a caller that needs to derive the
    /// next one from it (§2.3 — `headless::voice_restart_env` reads this to
    /// compute what the child should carry once voice is on).
    pub fn extra_env(&self) -> Vec<(String, String)> {
        self.cfg.extra_env.lock().unwrap().clone()
    }

    /// **Turn on voice** (§2.3, T35): replace the env the *next* spawn
    /// carries, without restarting anything. Voice was already started
    /// in-process (`start_local_audio`); this only makes a crash respawn
    /// come back with it on rather than headless again. A session the
    /// shell does not own is refused before anything is mutated — it was
    /// never going to be respawned from here.
    pub fn set_extra_env(&self, env: Vec<(String, String)>) -> Result<(), String> {
        if self.lock().attached_external {
            return Err("this session was started from a terminal".to_string());
        }
        *self.cfg.extra_env.lock().unwrap() = env;
        Ok(())
    }

    /// Menu, tray and ⌘Q all land here. Stopping the session before the process
    /// exits is the whole point: `app.exit(0)` on its own orphans the child,
    /// which keeps the vault lock and the port until someone finds it with
    /// `pgrep`.
    pub fn quit(&self) {
        self.stop();
    }

    // -- the crash-loop guard ----------------------------------------------

    /// Watches the child for an exit nobody asked for. An exit inside the
    /// window is respawned up to `crash_limit` times; the next one stops with
    /// "Ginu keeps stopping" and the log tail. Never silent, never infinite:
    /// a session that dies on boot would otherwise pin a CPU respawning
    /// forever behind a loading screen.
    fn start_monitor(&self) {
        let me = self.clone();
        std::thread::spawn(move || loop {
            std::thread::sleep(Duration::from_millis(250));

            {
                let st = me.lock();
                if st.stopping {
                    continue;
                }
                if st.child.is_none() || st.stage == Stage::Failed {
                    return;
                }
            }

            let status = match me.child_exit() {
                Some(status) => status,
                None => continue,
            };
            {
                let mut st = me.lock();
                if st.stopping {
                    continue;
                }
                if let Some(mut child) = st.child.take() {
                    let _ = child.wait();
                }
            }

            // A restart asked for over `run/session.sock` is a deliberate exit
            // wearing a crash's clothes. The session writes the marker before
            // it signals itself, so seeing it here means "respawn, and do not
            // count this".
            let requested = restart_marker(&me.cfg.home);
            let was_requested = requested.exists();
            if was_requested {
                let _ = fs::remove_file(&requested);
            } else if status.code() == Some(2) {
                // vori's own "cannot start, here is why" door
                // (`session.py`'s `run()`, `SystemExit(2)`): a deliberate
                // refusal, not a crash (§1 #2, G2). Respawning it just
                // re-runs the same refusal after a full warm-up, possibly
                // forever if each cycle outlasts `crash_window` — final,
                // with no respawn and no crash-loop counting.
                let _ = me.fail(format!(
                    "Ginu will not start ({}); it will not be restarted automatically",
                    exit_description(&status)
                ));
                return;
            } else {
                let now = Instant::now();
                let mut st = me.lock();
                while let Some(front) = st.exits.front() {
                    if now.duration_since(*front) > me.cfg.crash_window {
                        st.exits.pop_front();
                    } else {
                        break;
                    }
                }
                st.exits.push_back(now);
                if st.exits.len() > me.cfg.crash_limit {
                    drop(st);
                    let _ = me.fail(format!("Ginu keeps stopping ({})", exit_description(&status)));
                    return;
                }
            }

            me.set_stage(Stage::Starting, None);
            if me.spawn_and_wait().is_err() {
                return;
            }
            return; // spawn_and_wait started the next monitor
        });
    }
}

/// SIGKILL the child and everything in its process tree. Only ever called
/// with a `Child` this shell spawned.
///
/// Unix: the engine was spawned as a process-group leader (`process_group(0)`),
/// so its pgid is its pid and `kill(-pid)` reaches every worker that has not
/// deliberately left the group. Windows: `taskkill /T /F` walks the tree.
/// The plain `Child::kill` follows either way, as the guarantee for the pid.
fn kill_tree(child: &mut Child) {
    let pid = child.id();
    #[cfg(unix)]
    // SAFETY: `kill(2)` with a negated pid we spawned as a group leader.
    unsafe {
        libc_kill(-(pid as i32), 9 /* SIGKILL */);
    }
    #[cfg(windows)]
    {
        let mut cmd = Command::new("taskkill");
        cmd.args(["/T", "/F", "/PID", &pid.to_string()]);
        hide_console(&mut cmd);
        let _ = cmd.stdout(Stdio::null()).stderr(Stdio::null()).status();
    }
    let _ = child.kill();
}

/// The polite stop signal, per OS.
#[cfg(unix)]
fn interrupt(pid: u32) {
    // SAFETY: `kill(2)` with a pid this process owns and a signal number that
    // is always valid. The only failure is ESRCH, which the wait loop below
    // handles by finding the child already gone.
    unsafe {
        libc_kill(pid as i32, 2 /* SIGINT */);
    }
}

#[cfg(unix)]
extern "C" {
    #[link_name = "kill"]
    fn libc_kill(pid: i32, sig: i32) -> i32;
}

/// Windows has no signal the way Unix does. What plays the same role is
/// `GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, ...)` on the child's own
/// console — Python's default Windows handler turns CTRL_BREAK into the
/// same `KeyboardInterrupt` `run()` already catches for SIGINT, so nothing
/// changes on the session side (§1 #12, G14). This used to be a no-op,
/// which is why Quit on Windows always ran out the clock to `stop_grace`
/// and hard-killed the engine instead — every shutdown was the impolite
/// kind, never the one that lets `shutdown()` run.
///
/// Three things have to be true for this to reach the right process, not
/// this one:
/// - the child was spawned with `CREATE_NEW_PROCESS_GROUP` (`hide_console`,
///   below), so it has its own console process-group id to target instead
///   of sharing this shell's — `GenerateConsoleCtrlEvent` can send
///   `CTRL_C_EVENT` only to group 0 (everyone on the console), but a
///   `CTRL_BREAK_EVENT` can be aimed at one non-zero group;
/// - this process is itself attached to that console before it calls
///   `GenerateConsoleCtrlEvent` (a GUI-subsystem process is attached to
///   none by default), hence `AttachConsole(pid)`; and
/// - this process ignores the very event it is about to broadcast on that
///   console, via `SetConsoleCtrlHandler(NULL, TRUE)` — otherwise a shell
///   that briefly attached to the engine's console would exit alongside
///   the engine it meant to signal.
///
/// **Not exercised on real Windows.** The FFI surface follows the same
/// hand-declared pattern as the Job Object calls below it; what a unit test
/// here cannot prove is that CTRL_BREAK reaches Python's interrupt handling
/// specifically, only that some signal was delivered. Manual check: launch
/// ginu-desktop.exe, start a session, choose Quit, and read the last lines
/// of `session.log` — the ordinary shutdown sequence (`shutdown()`'s ON-37
/// lines) means the polite path ran; nothing but a truncated log means it
/// fell through to the `stop_grace` hard kill instead.
#[cfg(windows)]
fn interrupt(pid: u32) {
    const CTRL_BREAK_EVENT: u32 = 1;
    unsafe {
        SetConsoleCtrlHandler(std::ptr::null(), 1);
        if AttachConsole(pid) != 0 {
            GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, 0);
            FreeConsole();
        } else {
            eprintln!(
                "Ginu: could not attach to the engine's console to signal it ({}); \
                 it will be hard-killed after the grace period instead",
                std::io::Error::last_os_error()
            );
        }
        // Restored regardless of whether AttachConsole succeeded: a no-op
        // if this process was never attached in the first place.
        SetConsoleCtrlHandler(std::ptr::null(), 0);
    }
}

#[cfg(windows)]
extern "system" {
    fn AttachConsole(process_id: u32) -> i32;
    fn FreeConsole() -> i32;
    fn GenerateConsoleCtrlEvent(ctrl_event: u32, process_group_id: u32) -> i32;
    fn SetConsoleCtrlHandler(handler: *const std::ffi::c_void, add: i32) -> i32;
}

/// Win32's own `CREATE_NO_WINDOW` process creation flag (`processthreadsapi.h`).
/// Named here rather than left as a literal at the call site so a test can
/// pin the value: `CommandExt::creation_flags` takes a bare `u32` and there
/// is nothing else stopping a typo'd flag from compiling clean and still
/// spawning a visible console.
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;

/// Win32's `CREATE_NEW_PROCESS_GROUP` (`processthreadsapi.h`). Gives the
/// child its own console process-group id, distinct from this shell's —
/// without it, `interrupt`'s `GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, 0)`
/// can only target group 0, every process sharing the console including
/// this one.
#[cfg(windows)]
const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;

/// Every child this module spawns is invisible on Windows and unaffected
/// everywhere else — mirrors `interrupt()`'s cfg(unix)/cfg(windows) split
/// just above, so `spawn_child` calls this unconditionally rather than
/// carrying its own `#[cfg(windows)]` block.
#[cfg(windows)]
fn hide_console(cmd: &mut Command) {
    use std::os::windows::process::CommandExt;
    cmd.creation_flags(CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP);
}

#[cfg(not(windows))]
fn hide_console(_cmd: &mut Command) {}

// ---------------------------------------------------------------------------
// The engine dies with this process (Defect 1, winengine)
// ---------------------------------------------------------------------------
//
// `Supervisor::stop` (SIGINT, then SIGKILL) covers every exit this process
// itself chooses: Quit, the tray, ⌘Q, `RunEvent::ExitRequested`. None of
// those run when the process is torn down from outside — a crash, an OOM
// kill, a `taskkill`/`kill -9` aimed at the shell rather than the engine —
// and by default no OS ties a child's life to its parent's, so the engine
// is simply left running, holding the vault lock, port 8765 and (on
// Windows) the runtime tree's own DLLs. Each platform gets its own
// mechanism below because none of them share one: Windows has Job Objects,
// Linux has a per-thread parent-death signal, and macOS has neither.
//
// This is deliberately unrelated to `WindowEvent::CloseRequested` hiding
// `main` instead of closing it (app-owns D12, `lib.rs`): that is the
// window, not the process, and the engine outliving a *hidden* window is
// the documented, intended behaviour. What is fixed here is the engine
// outliving the *process* that spawned it, which no design document claims
// on purpose.

/// Win32 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (`winnt.h`). Declared by hand
/// rather than pulling in `windows-sys` for three functions and a struct —
/// this crate otherwise has zero direct Win32 FFI, and `interrupt`/
/// `libc_kill` above already declare the one Unix syscall they need the
/// same way.
#[cfg(windows)]
const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x00002000;

/// `JobObjectExtendedLimitInformation`, the `JOBOBJECTINFOCLASS` value
/// `SetInformationJobObject` needs to read the struct below as a
/// `JOBOBJECT_EXTENDED_LIMIT_INFORMATION` (`winnt.h`'s enum,9th member).
#[cfg(windows)]
const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS: i32 = 9;

/// Mirrors `JOBOBJECT_BASIC_LIMIT_INFORMATION` (`winnt.h`). Field types are
/// chosen to match its documented layout exactly — this is read by the
/// kernel via a raw pointer, so a wrong size or field order is a silent
/// miscompile, not a compile error.
#[cfg(windows)]
#[repr(C)]
struct JobObjectBasicLimitInformation {
    per_process_user_time_limit: i64,
    per_job_user_time_limit: i64,
    limit_flags: u32,
    minimum_working_set_size: usize,
    maximum_working_set_size: usize,
    active_process_limit: u32,
    affinity: usize,
    priority_class: u32,
    scheduling_class: u32,
}

/// Mirrors `IO_COUNTERS` (`winnt.h`), embedded in the struct below. Its
/// fields are never read or written by this module; it exists only so the
/// extended-limit struct has the right size and layout for the kernel.
#[cfg(windows)]
#[repr(C)]
struct IoCounters {
    read_operation_count: u64,
    write_operation_count: u64,
    other_operation_count: u64,
    read_transfer_count: u64,
    write_transfer_count: u64,
    other_transfer_count: u64,
}

/// Mirrors `JOBOBJECT_EXTENDED_LIMIT_INFORMATION` (`winnt.h`).
#[cfg(windows)]
#[repr(C)]
struct JobObjectExtendedLimitInformation {
    basic_limit_information: JobObjectBasicLimitInformation,
    io_info: IoCounters,
    process_memory_limit: usize,
    job_memory_limit: usize,
    peak_process_memory_used: usize,
    peak_job_memory_used: usize,
}

#[cfg(windows)]
extern "system" {
    fn CreateJobObjectW(security_attributes: *const std::ffi::c_void, name: *const u16) -> isize;
    fn SetInformationJobObject(
        job: isize,
        info_class: i32,
        info: *const std::ffi::c_void,
        info_len: u32,
    ) -> i32;
    fn AssignProcessToJobObject(job: isize, process: isize) -> i32;
    // Used only by the test below, which closes the job handle explicitly
    // to observe `KILL_ON_JOB_CLOSE` without waiting for the whole test
    // process to exit. Production code never calls this — see
    // `assign_kill_on_close_job`'s doc comment for why leaking the handle
    // is the point.
    #[allow(dead_code)] // only called by the test below, not by production spawn code
    fn CloseHandle(handle: isize) -> i32;
}

/// Assigns `child` to a fresh Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`,
/// so Windows kills it the instant this process's own handle table is torn
/// down — a clean exit, a crash, or an external `taskkill /F`, all the same
/// way, because none of those run `Supervisor::stop`'s SIGINT-equivalent
/// path.
///
/// The job handle returned by `CreateJobObjectW` is deliberately never
/// closed. That is the whole mechanism: its lifetime is left to this
/// process, so the OS closes it — and, per the limit flag, kills everything
/// still assigned to it — whenever this process's own handles go away, by
/// any means. A failure here is logged and not fatal to the spawn: the
/// engine still runs, just without this safety net, which is better than an
/// app that cannot launch because a Job Object couldn't be created.
#[cfg(windows)]
fn assign_kill_on_close_job(child: &Child) {
    use std::os::windows::io::AsRawHandle;

    // SAFETY: three well-known Win32 calls, each checked for the failure
    // value its own documentation defines (NULL for `CreateJobObjectW`,
    // zero for the two `BOOL`-returning calls). `child.as_raw_handle()` is
    // valid for the lifetime of `child`, which outlives this call.
    unsafe {
        let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
        if job == 0 {
            eprintln!(
                "Ginu: CreateJobObjectW failed ({}); the engine may outlive a crash or a forced kill",
                std::io::Error::last_os_error()
            );
            return;
        }

        let mut info: JobObjectExtendedLimitInformation = std::mem::zeroed();
        info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;

        let ok = SetInformationJobObject(
            job,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            &info as *const _ as *const std::ffi::c_void,
            std::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
        );
        if ok == 0 {
            eprintln!(
                "Ginu: SetInformationJobObject failed ({}); the engine may outlive a crash or a forced kill",
                std::io::Error::last_os_error()
            );
            return;
        }

        let ok = AssignProcessToJobObject(job, child.as_raw_handle() as isize);
        if ok == 0 {
            eprintln!(
                "Ginu: AssignProcessToJobObject failed ({}); the engine may outlive a crash or a forced kill",
                std::io::Error::last_os_error()
            );
        }
    }
}

/// Every spawn on Linux, routed through one dedicated thread that lives as
/// long as the process does.
///
/// `PR_SET_PDEATHSIG` (`prctl(2)`) is armed on the *thread* that forked the
/// child, not the process: "the signal will be sent when that thread
/// terminates, rather than after all the threads in the parent process
/// terminate." The supervisor spawns from a fresh `std::thread::spawn`
/// worker every time (`start_session_async`, the crash-loop monitor, a
/// restart) and that worker thread returns — and dies — within about a
/// minute of the engine starting (`wait_ready`'s poll budget), while the
/// engine itself is meant to run for hours. Arming the signal on that
/// worker would kill the engine on a schedule with nothing to do with the
/// app's own life. So every spawn goes through one thread, created once and
/// parked on a channel for the rest of the process's life, so the thread
/// the kernel binds the signal to never exits before the app does.
#[cfg(target_os = "linux")]
mod linux_spawn {
    use std::io;
    use std::os::unix::process::CommandExt;
    use std::process::{Child, Command};
    use std::sync::mpsc::{self, Sender};
    use std::sync::OnceLock;

    extern "C" {
        fn prctl(option: i32, arg2: u64, arg3: u64, arg4: u64, arg5: u64) -> i32;
    }

    const PR_SET_PDEATHSIG: i32 = 1;
    const SIGKILL: u64 = 9;

    type Job = (Command, Sender<io::Result<Child>>);

    fn worker() -> &'static Sender<Job> {
        static SENDER: OnceLock<Sender<Job>> = OnceLock::new();
        SENDER.get_or_init(|| {
            let (tx, rx) = mpsc::channel::<Job>();
            std::thread::spawn(move || {
                for (mut cmd, reply) in rx {
                    let _ = reply.send(cmd.spawn());
                }
            });
            tx
        })
    }

    /// Spawn `cmd` from the long-lived worker thread with `PR_SET_PDEATHSIG`
    /// armed in the child before `exec`, so the kernel kills the engine the
    /// instant this process's thread group is gone — a clean exit, a
    /// crash, or an external `kill -9`/OOM-kill, all the same way. SIGKILL
    /// rather than SIGTERM: nothing is listening for a polite signal once
    /// the parent that would have sent one no longer exists.
    pub fn spawn(mut cmd: Command) -> io::Result<Child> {
        // SAFETY: `pre_exec`'s closure runs in the forked child between
        // `fork` and `exec`, where only async-signal-safe calls are sound.
        // `prctl` is a single simple syscall, and the closure touches no
        // shared state.
        unsafe {
            cmd.pre_exec(|| {
                if prctl(PR_SET_PDEATHSIG, SIGKILL, 0, 0, 0) != 0 {
                    return Err(io::Error::last_os_error());
                }
                Ok(())
            });
        }
        let (reply_tx, reply_rx) = mpsc::channel();
        worker()
            .send((cmd, reply_tx))
            .map_err(|_| io::Error::other("Ginu's spawn worker thread is gone"))?;
        reply_rx
            .recv()
            .map_err(|_| io::Error::other("Ginu's spawn worker thread dropped its reply"))?
    }
}

/// macOS has neither a Job Object nor a parent-death signal a child can be
/// armed with from the parent side — `PR_SET_PDEATHSIG` is Linux-only, and
/// there is no Darwin equivalent that doesn't require the *child* to watch
/// for the parent's exit itself (which would mean changing the Python
/// engine, out of scope here). What's left, purely from this side, is a
/// tiny detached poller built out of nothing but `sh` and `kill` — no new
/// binary, no change to the engine.
///
/// `kill -0 <pid>` succeeds exactly while a process with that pid exists,
/// checking existence only — not that it is any particular process or a
/// child of anything — which is exactly what is needed: `watch_pid` is this
/// process's own pid, and once it stops existing (by any means), the loop
/// exits and kills the engine. The cost against a Job Object or
/// `PR_SET_PDEATHSIG` is a poll interval: up to ~1 s between this process
/// dying and the engine being killed, rather than instantaneous. Pid reuse
/// inside that one second is not a realistic risk on a modern kernel.
#[cfg(target_os = "macos")]
fn spawn_parent_death_reaper(watch_pid: u32, engine_pid: u32) {
    let script = format!(
        "while kill -0 {watch_pid} 2>/dev/null; do sleep 1; done; kill -9 -- -{engine_pid} 2>/dev/null; kill -9 {engine_pid} 2>/dev/null"
    );
    let result = Command::new("/bin/sh")
        .args(["-c", &script])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
    if let Err(e) = result {
        eprintln!(
            "Ginu: could not start the parent-death watch for the engine ({e}); \
             a crash or a forced kill may leave it running"
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicBool, Ordering};

    fn scratch(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "vori-sup-{}-{}-{:?}",
            name,
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn touch_exec(path: &Path) {
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, "#!/bin/sh\n").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(path, fs::Permissions::from_mode(0o755)).unwrap();
        }
    }

    // -- 5.3: runtime resolution -------------------------------------------

    #[test]
    fn bundle_runtime_wins_over_the_developer_link() {
        let res = scratch("res");
        let home = scratch("home");
        let bundled = bundle_python(&res);
        touch_exec(&bundled);
        let other = scratch("other").join("python3");
        touch_exec(&other);
        fs::write(
            link_path(&home),
            serde_json::json!({"python": other.to_str().unwrap(), "pythonpath": "/repo"})
                .to_string(),
        )
        .unwrap();

        let plan = resolve_runtime(&res, &home).unwrap();
        assert_eq!(plan.source, RuntimeSource::Bundle);
        assert_eq!(plan.python, bundled);
        assert!(
            plan.pythonpath.is_empty(),
            "the bundled install_only tree finds its own site-packages; \
             PYTHONPATH should be unset, not {:?}",
            plan.pythonpath
        );
    }

    #[test]
    fn bundle_python_is_runtime_bin_python3_not_a_python_subdirectory() {
        // §8.2's step_runtime unpacks the python-build-standalone tarball
        // and renames it straight to `runtime/` — there is no extra
        // `runtime/python/` level, matching release.py's `_assert_layout`.
        let res = scratch("res-shape");
        #[cfg(not(windows))]
        assert_eq!(
            bundle_python(&res),
            res.join("runtime").join("bin").join("python3")
        );
        #[cfg(windows)]
        assert_eq!(bundle_python(&res), res.join("runtime").join("python.exe"));
    }

    #[test]
    fn the_link_answers_when_there_is_no_bundle() {
        let res = scratch("res2");
        let home = scratch("home2");
        let py = scratch("py2").join("python3");
        touch_exec(&py);
        fs::write(
            link_path(&home),
            serde_json::json!({"python": py.to_str().unwrap(), "pythonpath": "/repo"}).to_string(),
        )
        .unwrap();

        let plan = resolve_runtime(&res, &home).unwrap();
        assert_eq!(plan.source, RuntimeSource::Link);
        assert_eq!(plan.python, py);
        assert_eq!(plan.pythonpath, vec![PathBuf::from("/repo")]);
    }

    #[test]
    fn a_link_pointing_at_nothing_is_not_found_and_names_both_paths() {
        let res = scratch("res3");
        let home = scratch("home3");
        fs::write(
            link_path(&home),
            r#"{"python": "/nope/python3", "pythonpath": "/repo"}"#,
        )
        .unwrap();

        let err = resolve_runtime(&res, &home).unwrap_err();
        let msg = err.to_string();
        assert!(msg.contains("Ginu's runtime was not found"), "{msg}");
        assert!(msg.contains(bundle_python(&res).to_str().unwrap()), "{msg}");
        assert!(msg.contains(link_path(&home).to_str().unwrap()), "{msg}");
    }

    #[test]
    fn a_non_executable_bundle_python_falls_through() {
        let res = scratch("res4");
        let home = scratch("home4");
        let bundled = bundle_python(&res);
        fs::create_dir_all(bundled.parent().unwrap()).unwrap();
        fs::write(&bundled, "not executable").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&bundled, fs::Permissions::from_mode(0o644)).unwrap();
            assert!(resolve_runtime(&res, &home).is_err());
        }
    }

    #[test]
    fn a_pythonpath_list_is_accepted_as_well_as_a_string() {
        assert_eq!(
            link_pythonpath(&serde_json::json!(["/a", "/b"])),
            vec![PathBuf::from("/a"), PathBuf::from("/b")]
        );
        assert_eq!(link_pythonpath(&serde_json::json!("")), Vec::<PathBuf>::new());
        assert_eq!(link_pythonpath(&serde_json::json!(null)), Vec::<PathBuf>::new());
    }

    // -- 5.4 / 5.5: the state machine with a fake child ---------------------

    /// A loopback listener that answers `GET /health` with a real vori body
    /// (`{"app": "vori", ...}`), so the real probe code — identity check
    /// included — is what the tests exercise. Any other path gets a bare 200
    /// with no such body, matching how a real engine's `/` differs from its
    /// `/health` and proving the supervisor is checking the latter, not just
    /// "any 200". `Drop` stops it.
    struct FakeSession {
        port: u16,
        stop: Arc<AtomicBool>,
    }

    impl FakeSession {
        fn start() -> Self {
            Self::start_on(0)
        }

        /// Like `start`, but on a caller-chosen port rather than an
        /// ephemeral one — needed when the fake session must appear only
        /// *after* a `Supervisor` has already been configured to talk to
        /// that exact port (T6's re-probe-on-exit-2 race).
        fn start_on(port: u16) -> Self {
            let listener = TcpListener::bind(("127.0.0.1", port)).unwrap();
            let port = listener.local_addr().unwrap().port();
            listener.set_nonblocking(true).unwrap();
            let stop = Arc::new(AtomicBool::new(false));
            let flag = stop.clone();
            std::thread::spawn(move || {
                while !flag.load(Ordering::Relaxed) {
                    match listener.accept() {
                        Ok((mut s, _)) => {
                            let mut buf = [0u8; 512];
                            let n = s.read(&mut buf).unwrap_or(0);
                            let req = String::from_utf8_lossy(&buf[..n]);
                            let path = req.split_whitespace().nth(1).unwrap_or("/");
                            if path == "/health" {
                                let body = br#"{"app":"vori","version":"test","boot":0,"pid":0,"headless":false,"local_audio":false,"clients":{"window":0,"browser":0,"vscode":0,"phone":0},"lanes_live":0,"ide":{"tabs":0,"live":0,"busy":0,"subagents":0},"dreamer_pending":false}"#;
                                let head = format!(
                                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                                    body.len()
                                );
                                let _ = s.write_all(head.as_bytes());
                                let _ = s.write_all(body);
                            } else {
                                let _ = s.write_all(
                                    b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok",
                                );
                            }
                        }
                        Err(_) => std::thread::sleep(Duration::from_millis(10)),
                    }
                }
            });
            // Don't return before the listener is actually answering, or the
            // first probe races the thread's first accept.
            for _ in 0..200 {
                if session_answers(port) {
                    break;
                }
                std::thread::sleep(Duration::from_millis(10));
            }
            Self { port, stop }
        }
    }

    impl Drop for FakeSession {
        fn drop(&mut self) {
            self.stop.store(true, Ordering::Relaxed);
        }
    }

    /// A loopback listener that answers every request with `200 OK` and a
    /// body that is not vori's `/health` shape — either not JSON at all, or
    /// JSON with no `app: "vori"`. Stands in for "some other program is
    /// bound to this port", the case identity checking exists to tell apart
    /// from an actual engine (§2.5, T6). `Drop` stops it.
    struct FakeOther {
        port: u16,
        stop: Arc<AtomicBool>,
    }

    impl FakeOther {
        fn start(body: &'static [u8]) -> Self {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let port = listener.local_addr().unwrap().port();
            listener.set_nonblocking(true).unwrap();
            let stop = Arc::new(AtomicBool::new(false));
            let flag = stop.clone();
            std::thread::spawn(move || {
                while !flag.load(Ordering::Relaxed) {
                    match listener.accept() {
                        Ok((mut s, _)) => {
                            let mut buf = [0u8; 512];
                            let _ = s.read(&mut buf);
                            let head = format!(
                                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                                body.len()
                            );
                            let mut response = head.into_bytes();
                            response.extend_from_slice(body);
                            let _ = s.write_all(&response);
                        }
                        Err(_) => std::thread::sleep(Duration::from_millis(10)),
                    }
                }
            });
            let addr: SocketAddr = format!("127.0.0.1:{port}").parse().unwrap();
            for _ in 0..200 {
                if TcpStream::connect_timeout(&addr, Duration::from_millis(50)).is_ok() {
                    break;
                }
                std::thread::sleep(Duration::from_millis(10));
            }
            Self { port, stop }
        }
    }

    impl Drop for FakeOther {
        fn drop(&mut self) {
            self.stop.store(true, Ordering::Relaxed);
        }
    }

    fn free_port() -> u16 {
        TcpListener::bind("127.0.0.1:0")
            .unwrap()
            .local_addr()
            .unwrap()
            .port()
    }

    // -- `engine_health` (the `/health` CORS gap-fix, T7) --------------------

    #[test]
    fn a_vori_engine_answers_with_its_health_fields() {
        let fake = FakeSession::start();
        let health = engine_health(fake.port);
        assert_eq!(health.local_audio, Some(false));
        assert_eq!(health.lanes_live, Some(0));
    }

    #[test]
    fn a_non_vori_body_on_the_port_answers_with_neither_field() {
        let fake = FakeOther::start(br#"{"local_audio": false, "lanes_live": 3}"#);
        let health = engine_health(fake.port);
        assert_eq!(health.local_audio, None);
        assert_eq!(health.lanes_live, None);
    }

    #[test]
    fn nothing_listening_answers_with_neither_field() {
        let health = engine_health(free_port());
        assert_eq!(health.local_audio, None);
        assert_eq!(health.lanes_live, None);
    }

    fn config(home: PathBuf, port: u16, argv: Vec<&str>) -> Config {
        let mut cfg = Config::new(home, scratch("res-unused"));
        cfg.port = port;
        cfg.argv = Some(argv.into_iter().map(String::from).collect());
        cfg.ready_timeout = Duration::from_secs(3);
        cfg.ready_poll = Duration::from_millis(50);
        cfg.stop_grace = Duration::from_millis(500);
        cfg.attach_grace = Duration::from_millis(600);
        cfg.crash_window = Duration::from_secs(30);
        cfg
    }

    #[test]
    fn a_fresh_supervisor_defaults_to_starting_not_gate() {
        // `gate_state()` (lib.rs) is what forces `Gate` when the agreement
        // isn't accepted; the supervisor itself has no opinion on
        // acceptance. On an already-accepted relaunch, `first_run_state`
        // can be invoked before `attach_or_spawn` (spawned on a background
        // thread) has run its first line — this is that exact window, and
        // a leftover `Gate` default there is what flashed the terms screen.
        let home = scratch("fresh-default");
        let sup = Supervisor::new(config(home, free_port(), vec!["false"]));
        assert_eq!(sup.status().stage, Stage::Starting);
    }

    #[test]
    fn an_answering_port_is_attached_to_and_nothing_is_spawned() {
        let fake = FakeSession::start();
        let home = scratch("attach");
        // `false` would exit instantly if it were ever spawned, and the
        // assertions below would see a child.
        let sup = Supervisor::new(config(home, fake.port, vec!["false"]));
        sup.attach_or_spawn().unwrap();

        let status = sup.status();
        assert_eq!(status.stage, Stage::Ready);
        assert!(status.attached_external);
        assert!(sup.lock().child.is_none(), "attached must not spawn");
    }

    #[test]
    fn restart_is_refused_by_name_on_an_attached_session() {
        let fake = FakeSession::start();
        let home = scratch("attach-restart");
        let sup = Supervisor::new(config(home, fake.port, vec!["false"]));
        sup.attach_or_spawn().unwrap();

        let why = sup.restart_session().unwrap_err();
        assert!(why.contains("started from a terminal"), "{why}");
    }

    #[test]
    fn a_port_held_by_something_that_is_not_vori_fails_by_name() {
        // Held, but never answers `GET /` — the §13 case.
        let held = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = held.local_addr().unwrap().port();
        let home = scratch("held");
        let sup = Supervisor::new(config(home, port, vec!["sleep", "30"]));

        let why = sup.attach_or_spawn().unwrap_err();
        assert!(why.contains("in use by another program"), "{why}");
        assert_eq!(sup.status().stage, Stage::Failed);
        assert!(sup.lock().child.is_none());
    }

    #[test]
    fn a_busy_terminal_engine_that_misses_the_first_probes_is_still_attached() {
        // Bound and accepting but silent for ~900 ms (a loaded engine), then
        // answering as vori. The old code failed "in use by another program"
        // on the first miss; the shell must wait it out and attach.
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        listener.set_nonblocking(true).unwrap();
        let started = Instant::now();
        let stop = Arc::new(AtomicBool::new(false));
        let flag = stop.clone();
        std::thread::spawn(move || {
            while !flag.load(Ordering::Relaxed) {
                if let Ok((mut s, _)) = listener.accept() {
                    if started.elapsed() < Duration::from_millis(900) {
                        continue; // dropped: no reply at all
                    }
                    let mut buf = [0u8; 512];
                    let _ = s.read(&mut buf);
                    let body = br#"{"app":"vori","version":"test"}"#;
                    let head = format!(
                        "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        body.len()
                    );
                    let _ = s.write_all(head.as_bytes());
                    let _ = s.write_all(body);
                }
                std::thread::sleep(Duration::from_millis(10));
            }
        });
        let mut cfg = config(scratch("busy-engine"), port, vec!["false"]);
        cfg.attach_grace = Duration::from_secs(5);
        let sup = Supervisor::new(cfg);
        sup.attach_or_spawn().unwrap();
        stop.store(true, Ordering::Relaxed);

        let status = sup.status();
        assert_eq!(status.stage, Stage::Ready);
        assert!(status.attached_external);
        assert!(sup.lock().child.is_none(), "attached must not spawn");
    }

    #[test]
    fn closing_the_app_never_stops_an_engine_it_did_not_start() {
        let fake = FakeSession::start();
        let sup = Supervisor::new(config(scratch("quit-foreign"), fake.port, vec!["false"]));
        sup.attach_or_spawn().unwrap();
        assert!(sup.attached_external());

        sup.quit();
        sup.stop();

        assert!(
            session_answers(fake.port),
            "the terminal's engine must still be answering after the app quits"
        );
        assert_eq!(sup.status().stage, Stage::Ready);
        assert!(!sup.lock().stopping, "stopping must not be left latched");
    }

    // -- T6: attach verifies identity; re-probe on losing a race -----------

    #[test]
    fn attach_requires_health_to_say_vori_not_just_any_200() {
        // (a) a vori answering `/health` is attached to, same as the
        // `FakeSession`-based tests elsewhere in this module.
        let fake = FakeSession::start();
        let home = scratch("t6-attach-vori");
        let sup = Supervisor::new(config(home, fake.port, vec!["false"]));
        sup.attach_or_spawn().unwrap();

        let status = sup.status();
        assert_eq!(status.stage, Stage::Ready);
        assert!(status.attached_external);
        assert!(sup.lock().child.is_none());
    }

    #[test]
    fn a_plain_200_with_non_vori_json_is_a_named_failure_not_an_attach() {
        // (b) something else on the port, answering with a 200 and JSON that
        // is not vori's `/health` shape.
        let fake = FakeOther::start(br#"{"app":"some-other-thing","ok":true}"#);
        let home = scratch("t6-other-json");
        let sup = Supervisor::new(config(home, fake.port, vec!["false"]));

        let why = sup.attach_or_spawn().unwrap_err();
        assert!(why.contains("in use by another program"), "{why}");
        assert_eq!(sup.status().stage, Stage::Failed);
        assert!(!sup.status().attached_external);
        assert!(sup.lock().child.is_none());
    }

    #[test]
    fn a_plain_200_with_a_non_json_body_is_a_named_failure_not_an_attach() {
        // (b), the non-JSON half.
        let fake = FakeOther::start(b"ok");
        let home = scratch("t6-other-text");
        let sup = Supervisor::new(config(home, fake.port, vec!["false"]));

        let why = sup.attach_or_spawn().unwrap_err();
        assert!(why.contains("in use by another program"), "{why}");
        assert_eq!(sup.status().stage, Stage::Failed);
        assert!(!sup.status().attached_external);
        assert!(sup.lock().child.is_none());
    }

    #[test]
    fn a_child_that_exits_2_reprobes_and_attaches_if_a_vori_answers() {
        // (c) this attempt's own child loses the race (exit 2), but a beat
        // later a *different* vori is answering `/health` on the same port —
        // the supervisor attaches to the winner instead of failing.
        let home = scratch("t6-race-won");
        let port = free_port();
        let sup = Supervisor::new(config(home, port, vec!["sh", "-c", "exit 2"]));

        // Started from a background thread, after a delay, so this proves a
        // re-probe rather than a session that was already there when
        // `spawn_and_wait` began (that's `attach_requires_health_...` above).
        let winner = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(150));
            FakeSession::start_on(port)
        });

        sup.spawn_and_wait().unwrap();

        let status = sup.status();
        assert_eq!(status.stage, Stage::Ready);
        assert!(
            status.attached_external,
            "the loser of the race must attach to the winner, not own it"
        );
        assert!(sup.lock().child.is_none());

        drop(winner.join().unwrap());
    }

    #[test]
    fn a_child_that_exits_2_and_nothing_ever_answers_fails_as_before() {
        // (d) no race winner ever shows up — the existing failure path,
        // just reached at the end of the ready budget instead of instantly.
        let home = scratch("t6-race-lost");
        let mut cfg = config(home, free_port(), vec!["sh", "-c", "exit 2"]);
        cfg.ready_timeout = Duration::from_millis(400);
        let sup = Supervisor::new(cfg);

        let why = sup.attach_or_spawn().unwrap_err();
        assert!(why.contains("exit code 2"), "{why}");
        assert_eq!(sup.status().stage, Stage::Failed);
        assert!(!sup.status().attached_external);
        assert!(sup.lock().child.is_none());
    }

    #[test]
    fn a_child_that_exits_before_ready_reports_its_code_and_the_log() {
        let home = scratch("earlyexit");
        fs::create_dir_all(home.join("logs")).unwrap();
        fs::write(log_path(&home), "boot line\nrefused: the vault lock is held\n").unwrap();
        let mut cfg = config(home.clone(), free_port(), vec!["sh", "-c", "exit 2"]);
        // Exit code 2 is now re-probed for a race winner up to the ready
        // budget (T6) rather than failed on the spot — kept short here since
        // this test has nothing that will ever answer.
        cfg.ready_timeout = Duration::from_millis(400);
        let sup = Supervisor::new(cfg);

        let why = sup.attach_or_spawn().unwrap_err();
        assert!(why.contains("exit code 2"), "{why}");
        let failure = sup.status().failure.unwrap();
        // Rotation moved the pre-existing log aside, so the tail is of the
        // file this spawn wrote — empty here, but present and readable.
        assert_eq!(failure.reason, why);
        assert!(log_path(&home).exists());
        assert!(home.join("logs").join("session.log.1").exists());
    }

    #[test]
    fn a_child_that_never_answers_times_out_by_name() {
        let home = scratch("timeout");
        let mut cfg = config(home, free_port(), vec!["sleep", "30"]);
        cfg.ready_timeout = Duration::from_millis(400);
        let sup = Supervisor::new(cfg);

        let why = sup.attach_or_spawn().unwrap_err();
        assert!(why.contains("no answer on"), "{why}");
        assert_eq!(sup.status().stage, Stage::Failed);
        // The child must not be left holding anything.
        assert!(sup.lock().child.is_none());
    }

    #[test]
    fn spawn_reaches_ready_and_stop_ends_the_child() {
        let fake = FakeSession::start();
        let home = scratch("spawn");
        // The port is already answering, so `attach_or_spawn` would attach.
        // Drive `spawn_and_wait` directly to test the spawn path against a
        // child that outlives the poll.
        let sup = Supervisor::new(config(home, fake.port, vec!["sleep", "30"]));
        sup.spawn_and_wait().unwrap();
        assert_eq!(sup.status().stage, Stage::Ready);
        let pid = sup.lock().child.as_ref().unwrap().id();

        sup.stop();
        assert!(sup.lock().child.is_none());
        // `kill -0` on a reaped pid fails; give the OS a moment either way.
        std::thread::sleep(Duration::from_millis(100));
        let alive = Command::new("kill")
            .args(["-0", &pid.to_string()])
            .status()
            .map(|s| s.success())
            .unwrap_or(false);
        assert!(!alive, "child {pid} survived stop()");
    }

    #[test]
    fn extra_env_reaches_the_spawned_child() {
        // The readiness probe is answered by `FakeSession`, a separate real
        // listener on `cfg.port` — the spawned child itself never has to
        // serve HTTP, so it's free to just dump its own environment.
        let fake = FakeSession::start();
        let home = scratch("extra-env");
        let out = home.join("env-capture.txt");
        let script = format!("env > {} ; sleep 30", out.display());
        let mut cfg = config(home, fake.port, vec!["sh", "-c", &script]);
        cfg.extra_env = Mutex::new(vec![
            ("VORI_LOCAL_AUDIO".to_string(), "0".to_string()),
            ("VORI_HEADLESS".to_string(), "1".to_string()),
        ]);
        let sup = Supervisor::new(cfg);
        sup.spawn_and_wait().unwrap();

        let deadline = Instant::now() + Duration::from_secs(5);
        let mut captured = String::new();
        while Instant::now() < deadline {
            if let Ok(body) = fs::read_to_string(&out) {
                captured = body;
                if !captured.is_empty() {
                    break;
                }
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(captured.contains("VORI_LOCAL_AUDIO=0"), "{captured}");
        assert!(captured.contains("VORI_HEADLESS=1"), "{captured}");
        sup.stop();
    }

    // -- `start_local_audio` (Turn on voice in-process, T35) ----------------

    #[test]
    fn the_engine_saying_voice_is_on_is_ok_with_its_sentence() {
        let fake = FakeOther::start(br#"{"ok": true, "why": "voice is on (earphones mode)"}"#);
        assert_eq!(
            start_local_audio(fake.port),
            Ok("voice is on (earphones mode)".to_string())
        );
    }

    #[test]
    fn the_engine_refusing_carries_its_reason_through() {
        let fake = FakeOther::start(br#"{"ok": false, "why": "this machine has no input device"}"#);
        assert_eq!(
            start_local_audio(fake.port),
            Err("this machine has no input device".to_string())
        );
    }

    #[test]
    fn an_engine_without_the_route_is_named_not_mistaken_for_success() {
        let fake = FakeOther::start(b"<html>404</html>");
        let err = start_local_audio(fake.port).unwrap_err();
        assert!(err.contains("without a restart"), "{err}");
    }

    #[test]
    fn the_launch_key_is_read_from_the_engines_file_and_sent() {
        let home = scratch("launch-key");
        assert_eq!(launch_key(&home), None);
        fs::create_dir_all(home.join("run")).unwrap();
        fs::write(home.join("run").join("launch-key"), "Ab-9_z\n").unwrap();
        assert_eq!(launch_key(&home).as_deref(), Some("Ab-9_z"));
        assert!(local_audio_request(1, Some("Ab-9_z")).contains("\r\nX-Vori-Key: Ab-9_z\r\n"));
        assert!(!local_audio_request(1, None).contains("X-Vori-Key"));
        // A file that isn't a key never becomes part of a request.
        fs::write(home.join("run").join("launch-key"), "a\r\nX: y").unwrap();
        assert_eq!(launch_key(&home), None);
    }

    #[test]
    fn nothing_listening_is_an_error_not_a_hang() {
        let err = start_local_audio(free_port()).unwrap_err();
        assert!(err.contains("didn't answer"), "{err}");
    }

    #[test]
    fn after_voice_is_on_a_respawn_carries_no_headless_env() {
        // Same env-dump technique as `extra_env_reaches_the_spawned_child`,
        // truncating (`>`, not `>>`) so the second spawn's capture is the
        // whole story — anything left over from the first spawn would be
        // the restart failing to apply the new env, not a false pass.
        //
        // `wait_ready` here is satisfied by `FakeSession` answering on the
        // port, which has nothing to do with whether the *actual* spawned
        // shell has reached its `env >` yet — so `restart_session`
        // can return before the new child has written anything at all, and
        // reading "non-empty" right after would just re-read the first
        // spawn's still-there file. The capture file is removed before the
        // restart so "appeared again" is the real signal, not "was already
        // there".
        let fake = FakeSession::start();
        let home = scratch("voice-restart-env");
        let out = home.join("env-capture.txt");
        let script = format!("env > {} ; sleep 30", out.display());
        let mut cfg = config(home, fake.port, vec!["sh", "-c", &script]);
        cfg.extra_env = Mutex::new(vec![
            ("VORI_LOCAL_AUDIO".to_string(), "0".to_string()),
            ("VORI_HEADLESS".to_string(), "1".to_string()),
        ]);
        let sup = Supervisor::new(cfg);
        sup.spawn_and_wait().unwrap();

        let read_capture = |deadline: Instant| -> String {
            let mut captured = String::new();
            while Instant::now() < deadline {
                if let Ok(body) = fs::read_to_string(&out) {
                    captured = body;
                    if !captured.is_empty() {
                        break;
                    }
                }
                std::thread::sleep(Duration::from_millis(50));
            }
            captured
        };

        let first = read_capture(Instant::now() + Duration::from_secs(5));
        assert!(first.contains("VORI_HEADLESS=1"), "{first}");

        // The Rust equivalent of `headless::voice_restart_env`'s own test:
        // spelled out here rather than called, so this test would fail if
        // `set_extra_env` itself stopped reaching the next spawn,
        // independent of whether that helper stays correct. The restart
        // stands in for the crash-loop monitor's respawn: same spawn path.
        let voice_env: Vec<(String, String)> = sup
            .extra_env()
            .into_iter()
            .filter(|(k, _)| k != "VORI_LOCAL_AUDIO" && k != "VORI_HEADLESS")
            .collect();
        sup.set_extra_env(voice_env).unwrap();
        fs::remove_file(&out).unwrap();
        sup.restart_session().unwrap();

        let second = read_capture(Instant::now() + Duration::from_secs(5));
        assert!(!second.is_empty(), "the restarted child never wrote its env");
        assert!(!second.contains("VORI_HEADLESS"), "{second}");
        assert!(!second.contains("VORI_LOCAL_AUDIO"), "{second}");
        sup.stop();
    }

    #[test]
    fn set_extra_env_is_refused_on_an_attached_session() {
        let fake = FakeSession::start();
        let home = scratch("voice-restart-attached");
        let sup = Supervisor::new(config(home, fake.port, vec!["false"]));
        sup.attach_or_spawn().unwrap();
        assert!(sup.status().attached_external);

        let err = sup
            .set_extra_env(vec![("X".to_string(), "1".to_string())])
            .unwrap_err();
        assert!(err.contains("started from a terminal"), "{err}");
        // Refused before it mutates anything the next legitimate restart
        // would pick up.
        assert!(sup.extra_env().is_empty());
    }

    #[test]
    fn a_normal_config_passes_neither_headless_var() {
        let fake = FakeSession::start();
        let home = scratch("no-extra-env");
        let out = home.join("env-capture.txt");
        let script = format!("env > {} ; sleep 30", out.display());
        // `extra_env` left at `Config::new`'s default: empty.
        let cfg = config(home, fake.port, vec!["sh", "-c", &script]);
        let sup = Supervisor::new(cfg);
        sup.spawn_and_wait().unwrap();

        let deadline = Instant::now() + Duration::from_secs(5);
        let mut captured = String::new();
        while Instant::now() < deadline {
            if let Ok(body) = fs::read_to_string(&out) {
                captured = body;
                if !captured.is_empty() {
                    break;
                }
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(!captured.contains("VORI_HEADLESS"), "{captured}");
        assert!(!captured.contains("VORI_LOCAL_AUDIO"), "{captured}");
        sup.stop();
    }

    #[test]
    fn a_crash_loop_respawn_keeps_the_headless_env() {
        // Same shape as `a_requested_restart_does_not_count_toward_the_crash_loop`:
        // the first run appends its env and exits quickly (an unexpected
        // exit, so the monitor respawns it); the second run appends again
        // and then sits, so the file's contents are frozen once `up` exists.
        let home = scratch("respawn-env");
        let fake = FakeSession::start();
        let ran = home.join("ran-once");
        let up = home.join("second-up");
        let out = home.join("env-capture.txt");
        let script = format!(
            "env | grep -E '^VORI_(HEADLESS|LOCAL_AUDIO)=' >> {out}; \
             if [ -f {ran} ]; then touch {up}; sleep 30; \
             else touch {ran}; sleep 0.15; exit 7; fi",
            out = out.display(),
            ran = ran.display(),
            up = up.display()
        );
        let mut cfg = config(home.clone(), fake.port, vec!["sh", "-c", &script]);
        cfg.crash_limit = 3;
        cfg.extra_env = Mutex::new(vec![
            ("VORI_LOCAL_AUDIO".to_string(), "0".to_string()),
            ("VORI_HEADLESS".to_string(), "1".to_string()),
        ]);
        let sup = Supervisor::new(cfg);
        sup.spawn_and_wait().unwrap();

        let deadline = Instant::now() + Duration::from_secs(10);
        while !up.exists() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(up.exists(), "the session was never respawned");

        let captured = fs::read_to_string(&out).unwrap_or_default();
        let occurrences = captured.matches("VORI_HEADLESS=1").count();
        assert_eq!(
            occurrences, 2,
            "expected the headless env on both the first spawn and the respawn:\n{captured}"
        );
        sup.stop();
    }

    #[test]
    fn stop_hard_kills_a_child_that_ignores_the_interrupt() {
        let fake = FakeSession::start();
        let home = scratch("sigkill");
        let sup = Supervisor::new(config(
            home,
            fake.port,
            vec!["sh", "-c", "trap '' INT; sleep 30"],
        ));
        sup.spawn_and_wait().unwrap();
        let pid = sup.lock().child.as_ref().unwrap().id();

        let t0 = Instant::now();
        sup.stop();
        assert!(t0.elapsed() >= Duration::from_millis(400), "grace was skipped");
        std::thread::sleep(Duration::from_millis(100));
        let alive = Command::new("kill")
            .args(["-0", &pid.to_string()])
            .status()
            .map(|s| s.success())
            .unwrap_or(false);
        assert!(!alive, "child {pid} survived the hard kill");
    }

    #[cfg(unix)]
    fn pid_alive(pid: &str) -> bool {
        Command::new("kill")
            .args(["-0", pid])
            .stderr(Stdio::null())
            .status()
            .map(|s| s.success())
            .unwrap_or(false)
    }

    /// The engine's workers are its children; the hard kill used to take only
    /// the engine's own pid and leave them running. Goes through the real
    /// spawn (process group) and the real `stop` -> `kill_child` (group kill):
    /// reverting either leaves the grandchild alive.
    #[test]
    #[cfg(unix)]
    fn stop_hard_kill_takes_the_engines_children_with_it() {
        let fake = FakeSession::start();
        let home = scratch("sigkill-tree");
        let pidfile = home.join("grandchild.pid");
        let script = format!(
            "trap '' INT; sleep 31 & echo $! > '{}'; wait",
            pidfile.display()
        );
        let sup = Supervisor::new(config(home, fake.port, vec!["sh", "-c", &script]));
        sup.spawn_and_wait().unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while !pidfile.exists() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(20));
        }
        let grandchild = fs::read_to_string(&pidfile).unwrap().trim().to_string();
        assert!(pid_alive(&grandchild), "the worker never started");

        sup.stop();
        std::thread::sleep(Duration::from_millis(200));
        let alive = pid_alive(&grandchild);
        if alive {
            let _ = Command::new("kill").args(["-9", &grandchild]).status();
        }
        assert!(!alive, "worker {grandchild} outlived the hard kill");
    }

    /// `hard_kill` (the quit watchdog's last resort) is a no-op without an
    /// owned child, so a terminal's engine is never touched.
    #[test]
    fn hard_kill_leaves_an_engine_it_did_not_start() {
        let fake = FakeSession::start();
        let sup = Supervisor::new(config(scratch("hard-foreign"), fake.port, vec!["false"]));
        sup.attach_or_spawn().unwrap();
        assert!(sup.attached_external());
        sup.hard_kill();
        assert!(session_answers(fake.port));
    }

    #[test]
    fn four_unexpected_exits_in_the_window_stop_with_vori_keeps_stopping() {
        let home = scratch("crashloop");
        // Answers the port so `wait_ready` succeeds, then the child exits on
        // its own — an unexpected exit, every time.
        let fake = FakeSession::start();
        let mut cfg = config(home, fake.port, vec!["sh", "-c", "sleep 0.15; exit 7"]);
        cfg.crash_limit = 3;
        let sup = Supervisor::new(cfg);
        sup.spawn_and_wait().unwrap();

        let deadline = Instant::now() + Duration::from_secs(10);
        loop {
            let status = sup.status();
            if status.stage == Stage::Failed {
                let failure = status.failure.unwrap();
                assert!(failure.reason.contains("Ginu keeps stopping"), "{failure:?}");
                break;
            }
            assert!(Instant::now() < deadline, "never gave up: {status:?}");
            std::thread::sleep(Duration::from_millis(50));
        }
        assert_eq!(sup.lock().exits.len(), 4, "counted the wrong number of exits");
    }

    #[test]
    fn a_requested_restart_does_not_count_toward_the_crash_loop() {
        let home = scratch("requested");
        let fake = FakeSession::start();
        fs::create_dir_all(home.join("run")).unwrap();
        // The first child writes the marker before exiting, exactly as the
        // session's `restart` verb does; the respawned one stays up. `ran`
        // distinguishes the two runs — the marker itself cannot, because the
        // supervisor consumes it.
        let ran = home.join("ran-once");
        let up = home.join("second-up");
        let script = format!(
            "if [ -f {ran} ]; then touch {up}; sleep 30; \
             else touch {ran}; touch {marker}; sleep 0.15; exit 0; fi",
            ran = ran.display(),
            up = up.display(),
            marker = restart_marker(&home).display()
        );
        let sup = Supervisor::new(config(home.clone(), fake.port, vec!["sh", "-c", &script]));
        sup.spawn_and_wait().unwrap();

        let deadline = Instant::now() + Duration::from_secs(10);
        while !up.exists() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(up.exists(), "the session was never respawned");
        assert!(!restart_marker(&home).exists(), "the marker was never consumed");
        assert_eq!(sup.status().stage, Stage::Ready);
        assert!(sup.lock().exits.is_empty(), "a requested restart was counted");
        sup.stop();
    }

    #[test]
    fn log_tail_returns_the_last_lines_only() {
        let home = scratch("tail");
        fs::create_dir_all(home.join("logs")).unwrap();
        let body: String = (1..=100).map(|i| format!("line {i}\n")).collect();
        fs::write(log_path(&home), body).unwrap();
        let tail = log_tail(&home, 40);
        assert_eq!(tail.len(), 40);
        assert_eq!(tail[0], "line 61");
        assert_eq!(tail[39], "line 100");
    }

    #[test]
    fn log_tail_survives_a_byte_that_is_not_valid_utf8() {
        // Red-proves the from_utf8_lossy fix (§1 #10, G2): with a plain
        // `read_to_string`, one invalid byte anywhere in the file makes the
        // whole read fail and `body` stays empty, so a Windows traceback
        // through a non-ASCII path (`C:\Users\José\`, written in the ANSI
        // code page) reported as an empty tail instead of the traceback.
        let home = scratch("badutf8");
        fs::create_dir_all(home.join("logs")).unwrap();
        let mut body = b"first line\ntraceback through C:\\Users\\Jos".to_vec();
        body.push(0xE9); // Latin-1 'e' with an acute accent, invalid on its own as UTF-8
        body.extend_from_slice(b"\\vori\\last line is still here\n");
        fs::write(log_path(&home), body).unwrap();

        let tail = log_tail(&home, 40);
        assert_eq!(tail.len(), 2, "{tail:?}");
        assert_eq!(tail[0], "first line");
        assert!(
            tail[1].ends_with("last line is still here"),
            "the line after the bad byte must survive: {tail:?}"
        );
    }

    // -- G2: exit-status wording ---------------------------------------------

    #[test]
    fn ntstatus_codes_get_a_name() {
        assert_eq!(
            ntstatus_name(0xC000_0135),
            Some("STATUS_DLL_NOT_FOUND: a required DLL is missing")
        );
        assert_eq!(
            ntstatus_name(0xC000_007B),
            Some("STATUS_INVALID_IMAGE_FORMAT: wrong architecture (a 32/64-bit or ARM/x64 mismatch)")
        );
        assert_eq!(
            ntstatus_name(0xC000_0005),
            Some("STATUS_ACCESS_VIOLATION: access violation")
        );
        assert_eq!(ntstatus_name(0), None);
    }

    #[test]
    #[cfg(unix)]
    fn common_unix_signals_get_a_name() {
        assert_eq!(signal_name(9), Some("SIGKILL"));
        assert_eq!(signal_name(11), Some("SIGSEGV"));
        assert_eq!(signal_name(15), Some("SIGTERM"));
        assert_eq!(signal_name(31), None);
    }

    #[test]
    #[cfg(unix)]
    fn exit_description_names_a_signal_and_an_exit_code() {
        use std::os::unix::process::ExitStatusExt;
        let killed = ExitStatus::from_raw(9); // WIFSIGNALED, signal 9
        assert_eq!(exit_description(&killed), "killed by signal 9 (SIGKILL)");
        let exited = ExitStatus::from_raw(2 << 8); // WIFEXITED, code 2
        assert_eq!(exit_description(&exited), "exit code 2");
    }

    #[test]
    #[cfg(windows)]
    fn exit_description_names_a_windows_loader_failure() {
        use std::os::windows::process::ExitStatusExt;
        let status = ExitStatus::from_raw(0xC000_0135u32);
        assert_eq!(
            exit_description(&status),
            "exit code -1073741515 (STATUS_DLL_NOT_FOUND: a required DLL is missing)"
        );
    }

    #[test]
    fn exit_code_2_is_final_and_never_respawned() {
        // Red-proves G2's "don't respawn on exit 2": before the fix, this
        // looped through the crash window and eventually failed with "vori
        // keeps stopping" after `crash_limit` respawns, instead of stopping
        // on the very first exit with a message that says the refusal was
        // deliberate.
        let home = scratch("exit2final");
        let fake = FakeSession::start();
        let mut cfg = config(home, fake.port, vec!["sh", "-c", "sleep 0.15; exit 2"]);
        cfg.crash_limit = 3;
        let sup = Supervisor::new(cfg);
        sup.spawn_and_wait().unwrap();

        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            let status = sup.status();
            if status.stage == Stage::Failed {
                let failure = status.failure.unwrap();
                assert!(
                    !failure.reason.contains("Ginu keeps stopping"),
                    "exit 2 must be reported as a deliberate refusal, not a crash loop: {failure:?}"
                );
                assert!(failure.reason.contains("exit code 2"), "{failure:?}");
                break;
            }
            assert!(Instant::now() < deadline, "never gave up: {status:?}");
            std::thread::sleep(Duration::from_millis(50));
        }
        assert_eq!(
            sup.lock().exits.len(),
            0,
            "exit code 2 is never respawned at all, so nothing should have been counted \
             toward the crash-loop window"
        );
    }

    // -- Windows: no visible console ---------------------------------------

    #[test]
    #[cfg(windows)]
    fn create_no_window_matches_the_documented_win32_value() {
        // Pinned against the constant Microsoft documents for
        // CREATE_NO_WINDOW, so a typo'd literal at the call site fails here
        // instead of shipping a console that flashes on every launch.
        assert_eq!(CREATE_NO_WINDOW, 0x0800_0000);
    }

    #[test]
    #[cfg(windows)]
    fn create_new_process_group_matches_the_documented_win32_value() {
        // Pinned the same way: without this exact flag, `interrupt`'s
        // CTRL_BREAK reaches every process on the console, this shell
        // included, instead of the engine alone (G14).
        assert_eq!(CREATE_NEW_PROCESS_GROUP, 0x0000_0200);
    }

    #[test]
    #[cfg(windows)]
    fn hide_console_spawns_a_child_that_still_runs_and_exits_cleanly() {
        // std::process::Command exposes no getter for creation_flags once
        // set, so this cannot read the flag back off `cmd` — it can only
        // prove `hide_console` does not stop the child from starting or
        // from being waited on normally, which is the failure mode a wrong
        // flags value (rather than a missing one) would cause.
        let mut cmd = Command::new("cmd");
        cmd.args(["/c", "exit", "0"]);
        hide_console(&mut cmd);
        let status = cmd.status().expect("cmd.exe is always on a Windows PATH");
        assert!(status.success());
    }

    // -- G14: the Windows stop signal ----------------------------------------

    #[test]
    #[cfg(windows)]
    fn interrupt_sends_ctrl_break_and_the_child_exits() {
        // Proves the mechanism (a process on its own console group receives
        // CTRL_BREAK and its default handler terminates it), not the claim
        // in `interrupt`'s own doc comment (that Python maps CTRL_BREAK to
        // the same `KeyboardInterrupt` SIGINT gets) — that needs the manual
        // check described there, on a real Windows box running the actual
        // engine.
        use std::os::windows::process::CommandExt;
        let mut child = Command::new("cmd")
            .args(["/c", "timeout", "/t", "30"])
            .creation_flags(CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP)
            .spawn()
            .unwrap();
        let pid = child.id();

        interrupt(pid);

        let deadline = Instant::now() + Duration::from_secs(5);
        let mut alive = true;
        while Instant::now() < deadline {
            alive = child.try_wait().unwrap().is_none();
            if !alive {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        assert!(!alive, "child {pid} survived CTRL_BREAK");
    }

    // -- Defect 1: the engine dies with this process ------------------------

    #[test]
    #[cfg(windows)]
    fn job_object_kill_on_close_matches_the_documented_win32_value() {
        // Pinned against the constant Microsoft documents for
        // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, so a typo'd literal fails here
        // instead of silently no-op'ing the whole mechanism.
        assert_eq!(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, 0x2000);
    }

    #[test]
    #[cfg(windows)]
    fn assigning_a_child_to_a_kill_on_close_job_kills_it_when_the_job_handle_closes() {
        // Provable here (unlike the real bug, which needs a second OS
        // process to outlive): spawn a child, put it in a job with
        // KILL_ON_JOB_CLOSE, then explicitly close the job handle rather
        // than waiting for this whole test process to exit — the same
        // event that happens automatically when ginu-desktop.exe itself
        // terminates, by any means.
        use std::os::windows::io::AsRawHandle;

        let mut child = Command::new("cmd")
            .args(["/c", "timeout", "/t", "30"])
            .spawn()
            .unwrap();
        let pid = child.id();

        unsafe {
            let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            assert!(job != 0, "CreateJobObjectW failed");

            let mut info: JobObjectExtendedLimitInformation = std::mem::zeroed();
            info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = SetInformationJobObject(
                job,
                JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                &info as *const _ as *const std::ffi::c_void,
                std::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
            );
            assert!(ok != 0, "SetInformationJobObject failed");

            let ok = AssignProcessToJobObject(job, child.as_raw_handle() as isize);
            assert!(ok != 0, "AssignProcessToJobObject failed");

            CloseHandle(job);
        }

        let deadline = Instant::now() + Duration::from_secs(5);
        let mut alive = true;
        while Instant::now() < deadline {
            alive = child.try_wait().unwrap().is_none();
            if !alive {
                break;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(!alive, "child {pid} survived the job handle closing");
    }

    #[test]
    #[cfg(target_os = "macos")]
    fn the_parent_death_reaper_kills_the_engine_when_the_watched_pid_disappears() {
        // A stand-in for ginu-desktop's own pid: an ordinary child process
        // distinct from this test process, so killing it doesn't kill the
        // test run.
        let mut watched = Command::new("sleep").arg("30").spawn().unwrap();
        let watched_pid = watched.id();

        let mut engine = Command::new("sh")
            .args(["-c", "trap '' TERM; sleep 30"])
            .spawn()
            .unwrap();
        let engine_pid = engine.id();

        spawn_parent_death_reaper(watched_pid, engine_pid);

        // Give the reaper a moment to start its first poll before killing
        // the watched pid, then give it up to a few poll periods to react.
        std::thread::sleep(Duration::from_millis(200));
        watched.kill().unwrap();
        let _ = watched.wait();

        let deadline = Instant::now() + Duration::from_secs(5);
        let mut alive = true;
        while Instant::now() < deadline {
            alive = engine.try_wait().unwrap().is_none();
            if !alive {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        assert!(!alive, "engine {engine_pid} survived the watched pid's death");
        let _ = engine.kill();
        let _ = engine.wait();
    }

    #[test]
    #[cfg(target_os = "linux")]
    fn pr_set_pdeathsig_kills_the_engine_when_the_spawning_thread_exits_normally() {
        // The exact false-positive this design avoids: if PDEATHSIG were
        // armed on a short-lived `std::thread::spawn` worker instead of the
        // persistent one inside `linux_spawn`, the engine would die here —
        // even though nothing asked it to stop and the app is still
        // running. Spawning through `linux_spawn::spawn` and then letting
        // the *calling* thread (this test thread, standing in for
        // `start_session_async`'s worker) end must NOT kill the child.
        let mut child = linux_spawn::spawn(
            std::process::Command::new("sh").args(["-c", "sleep 3; echo done"]),
        )
        .unwrap();

        let handle = std::thread::spawn(move || {
            // Nothing else to do — the thread's only job was to exist long
            // enough to call `spawn`, then end, exactly like
            // `start_session_async`'s closure returning after
            // `attach_or_spawn` finishes.
        });
        handle.join().unwrap();

        // The forking thread inside `linux_spawn` is a different, persistent
        // thread and must still be alive, so the child must still be alive
        // too, well past when a wrongly-scoped PDEATHSIG would have fired.
        std::thread::sleep(Duration::from_millis(500));
        assert!(
            child.try_wait().unwrap().is_none(),
            "the engine died when an unrelated thread exited, not when the process did"
        );
        let _ = child.kill();
        let _ = child.wait();
    }

    // NOT provable from a unit test, on any machine this ran on: that the
    // kernel actually delivers PR_SET_PDEATHSIG when the *real OS process*
    // dies (as opposed to one thread inside it, which the test above does
    // cover). Proving that needs a second real process — spawn ginu-desktop,
    // note the engine's pid from `ps --ppid <ginu-desktop pid>`, `kill -9`
    // ginu-desktop, and confirm the engine's pid is gone within a second or
    // two. A cross-process re-exec of the test binary itself was tried and
    // dropped: cargo test's own stdout capturing between the compiled test
    // binary and a filtered re-invocation of itself is exactly the kind of
    // thing that is easy to get subtly wrong and expensive to debug without
    // a Linux box to run it on, which is a worse trade than a manual check.

    #[test]
    fn log_rotation_keeps_one_generation() {
        let home = scratch("rotate");
        fs::create_dir_all(home.join("logs")).unwrap();
        fs::write(log_path(&home), "first\n").unwrap();
        rotate_log(&home).unwrap();
        fs::write(log_path(&home), "second\n").unwrap();
        rotate_log(&home).unwrap();
        assert_eq!(
            fs::read_to_string(home.join("logs").join("session.log.1")).unwrap(),
            "second\n"
        );
    }
}
