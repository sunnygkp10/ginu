//! The first-run record, from the shell's side (onboarding design §1.3).
//!
//! `~/.vori/first-run.json` is the **only** cross-process contract between the
//! shell and the session: one JSON file, mode 0600, holding the agreement the
//! user accepted, the usage-reporting decision, and how far first run got.
//! Written by the shell at exactly one moment — the gate, §2.4, the one moment
//! no session exists — and by the session at every moment afterwards. There are
//! never two live writers, which is what makes a plain read-modify-write here
//! safe without a lock.
//!
//! This module resolves the vori home *exactly* as `vori/storage/paths.py`
//! does: `VORI_HOME` if set, else `$HOME/.vori`. If those two ever disagree the
//! shell writes a record the session never reads, and first run silently
//! repeats forever — so the rule is one line of code in each language and no
//! cleverness in either.
//!
//! Nothing else under the home is touched from Rust. Declining must leave
//! nothing but the decline marker (ON-6): no vault, no lock, no recordings
//! directory. Those are all the session's to create, and the session is not
//! running yet.

use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

/// The schema version this shell writes. Bumped only when the shape changes in
/// a way `record.py` has to branch on.
pub const SCHEMA: u32 = 1;

/// `~/.vori`, or `VORI_HOME` when set — `vori/storage/paths.py:18-23`, in Rust.
///
/// `VORI_HOME` wins even when empty-after-expansion is nonsense, for the same
/// reason it does in Python: a test that points the whole store at a scratch
/// directory must not have one process quietly opt out of it.
pub fn home() -> PathBuf {
    if let Some(over) = std::env::var_os("VORI_HOME") {
        let over = over.to_string_lossy().to_string();
        if !over.is_empty() {
            return expand_user(&over);
        }
    }
    user_home().join(".vori")
}

/// `$HOME` — but in Python's own *order*, which is platform-dependent and
/// not simply "check HOME, then USERPROFILE" everywhere (§1 #12, G14).
///
/// On Unix, `posixpath.expanduser` (what `Path.home()` calls) reads `HOME`
/// first, same as here. On Windows, `ntpath.expanduser` reads `USERPROFILE`
/// and never looks at `HOME` at all. This function used to check `HOME`
/// first unconditionally — fine on Unix, wrong on Windows, where Git for
/// Windows sets `HOME` in every shell and terminal it opens, often to a
/// value that is not `USERPROFILE`. From a Git Bash launch, this and
/// Python's own `Path.home()` silently resolved to two different
/// directories, so `home()` below (and `supervisor.rs`'s `spawn_child`,
/// which shares this same function for the child's cwd) disagreed with
/// where the session itself looked for `~/.vori` — first run repeated on
/// every launch, and `first-run.json` and `session.log` split across two
/// homes with nothing in either explaining why.
///
/// Reused by `supervisor.rs` for the child's working directory, so this is
/// the one place the precedence is decided, not two. `spawn_child` also now
/// passes `VORI_HOME` to the child explicitly (`storage/paths.py` treats it
/// as authoritative when set) as a second, independent guard against the
/// same two resolutions ever disagreeing again.
pub(crate) fn user_home() -> PathBuf {
    #[cfg(windows)]
    {
        if let Some(p) = std::env::var_os("USERPROFILE") {
            return PathBuf::from(p);
        }
        if let Some(p) = std::env::var_os("HOME") {
            return PathBuf::from(p);
        }
        PathBuf::from(".")
    }
    #[cfg(not(windows))]
    {
        std::env::var_os("HOME")
            .map(PathBuf::from)
            .or_else(|| std::env::var_os("USERPROFILE").map(PathBuf::from))
            .unwrap_or_else(|| PathBuf::from("."))
    }
}

/// `~`-expansion, matching `Path(...).expanduser()` for the only two forms
/// anyone writes into `VORI_HOME`: a bare `~` and `~/...`.
fn expand_user(raw: &str) -> PathBuf {
    if raw == "~" {
        return user_home();
    }
    if let Some(rest) = raw.strip_prefix("~/") {
        return user_home().join(rest);
    }
    PathBuf::from(raw)
}

/// The home, created `0700` if absent. The first failure mode the gate shows
/// (§13, "Ginu can't write to `<home>`") is this returning `Err`.
pub fn ensure_home() -> io::Result<PathBuf> {
    let dir = home();
    ensure_dir(&dir)?;
    Ok(dir)
}

pub fn ensure_dir(dir: &Path) -> io::Result<()> {
    if !dir.exists() {
        fs::create_dir_all(dir)?;
        set_mode(dir, 0o700)?;
    }
    Ok(())
}

pub fn record_path() -> PathBuf {
    home().join("first-run.json")
}

#[cfg(unix)]
fn set_mode(path: &Path, mode: u32) -> io::Result<()> {
    use std::os::unix::fs::PermissionsExt;
    fs::set_permissions(path, fs::Permissions::from_mode(mode))
}

#[cfg(not(unix))]
fn set_mode(_path: &Path, _mode: u32) -> io::Result<()> {
    // Windows has no mode bits; the file inherits the user profile's ACL,
    // which is already owner-only. Named rather than silently skipped so
    // platform-independence has something to point at.
    Ok(())
}

/// What was agreed to, and when. `sha256` is over the shipped Markdown bytes:
/// it, not the version string, is what binds the record to the text the user
/// actually saw (§2.4).
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Agreement {
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub sha256: String,
    #[serde(default)]
    pub accepted_at: Option<String>,
    #[serde(default)]
    pub app_version: String,
    #[serde(default)]
    pub declined_at: Option<String>,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Notice {
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub sha256: String,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Reporting {
    #[serde(default)]
    pub enabled: bool,
    #[serde(default)]
    pub disclosure_version: String,
    #[serde(default)]
    pub decided_at: Option<String>,
    #[serde(default)]
    pub app_version: String,
    #[serde(default)]
    pub changed_at: Option<String>,
}

/// The record as the shell sees it.
///
/// `extra` is not decoration. The session owns `pending_engine`, `scan_roots`
/// and `imports` (§1.3) and the shell has no business understanding them — but
/// a re-acceptance after a terms change (§2.5) rewrites this file on a home
/// where first run already completed, and dropping fields it did not recognise
/// would quietly erase the user's import history. Flattening the unknown
/// remainder back out on write is what makes "the shell writes the agreement,
/// the session writes everything else" true rather than aspirational.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct FirstRunRecord {
    #[serde(default = "default_schema")]
    pub schema: u32,
    #[serde(default)]
    pub agreement: Agreement,
    #[serde(default)]
    pub privacy_notice: Notice,
    #[serde(default)]
    pub reporting: Reporting,
    #[serde(default)]
    pub steps: BTreeMap<String, String>,
    #[serde(default)]
    pub completed_at: Option<String>,
    #[serde(flatten)]
    pub extra: Map<String, Value>,
}

fn default_schema() -> u32 {
    SCHEMA
}

impl Default for FirstRunRecord {
    fn default() -> Self {
        Self {
            schema: SCHEMA,
            agreement: Agreement::default(),
            privacy_notice: Notice::default(),
            reporting: Reporting::default(),
            steps: BTreeMap::new(),
            completed_at: None,
            extra: Map::new(),
        }
    }
}

impl FirstRunRecord {
    /// True when an agreement was accepted — not merely presented. A record
    /// holding only `declined_at` answers `false`, which is what re-shows the
    /// gate on the next launch (ON-6).
    pub fn accepted(&self) -> bool {
        self.agreement
            .accepted_at
            .as_deref()
            .map(|s| !s.is_empty())
            .unwrap_or(false)
    }

    /// First run is over: every step is `done` or `skipped` (ON-44). The shell
    /// reads this for exactly one decision — whether to arm the microphone at
    /// launch without waiting for a click (§7.1).
    pub fn completed(&self) -> bool {
        self.completed_at
            .as_deref()
            .map(|s| !s.is_empty())
            .unwrap_or(false)
    }
}

/// The agreement text this build ships, as `build.rs` compiled it in.
///
/// `None` means the build has no legal manifest at all — the state of the tree
/// until onboarding Phase 2 writes `legal/legal.json`. The gate treats that as
/// a refusal to record anything, which is the only safe reading: an acceptance
/// whose hash matches nothing is not evidence of anything.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Legal {
    pub terms: Notice,
    pub privacy: Notice,
    #[serde(default)]
    pub disclosure_version: String,
}

pub fn shipped_legal() -> Option<Legal> {
    let raw = option_env!("VORI_LEGAL_JSON").unwrap_or("");
    if raw.trim().is_empty() {
        return None;
    }
    serde_json::from_str::<Legal>(raw).ok()
}

/// §2.5: the gate is re-presented when the shipped agreement is not the one in
/// the record. A different version is the ordinary case. A *same* version with
/// a different hash is a release mistake — the text changed without a bump —
/// and re-presenting is the safe reading of it, so both are one comparison.
pub fn matches_shipped(rec: &FirstRunRecord, legal: &Legal) -> bool {
    rec.agreement.version == legal.terms.version
        && rec.agreement.sha256 == legal.terms.sha256
        && rec.privacy_notice.version == legal.privacy.version
        && rec.privacy_notice.sha256 == legal.privacy.sha256
}

/// Read the record. `Ok(None)` means "no first run has happened here".
///
/// A file that will not parse is renamed `first-run.json.bad-<date>` and
/// reported as absent, the same convention `record.py` uses on the Python side
/// and for the same reason: the gate is recoverable, but a record silently
/// overwritten is evidence destroyed. Only one of the two processes is ever
/// live at the moment this runs, so the two renamers cannot race.
pub fn load() -> io::Result<Option<FirstRunRecord>> {
    let path = record_path();
    let raw = match fs::read_to_string(&path) {
        Ok(raw) => raw,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e),
    };
    match serde_json::from_str::<FirstRunRecord>(&raw) {
        Ok(rec) => Ok(Some(rec)),
        Err(_) => {
            let aside = path.with_extension(format!("json.bad-{}", today()));
            let _ = fs::rename(&path, &aside);
            Ok(None)
        }
    }
}

/// Write the record atomically at mode 0600: a temp file in the same directory
/// (so the rename cannot cross a filesystem), then `rename`. A half-written
/// record is a first run that repeats; there is no version of this worth doing
/// non-atomically.
pub fn save(rec: &FirstRunRecord) -> io::Result<()> {
    let dir = ensure_home()?;
    let path = dir.join("first-run.json");
    let tmp = dir.join(format!(".first-run.json.tmp-{}", std::process::id()));
    let body = serde_json::to_string_pretty(rec)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    fs::write(&tmp, body.as_bytes())?;
    set_mode(&tmp, 0o600)?;
    match fs::rename(&tmp, &path) {
        Ok(()) => Ok(()),
        Err(e) => {
            let _ = fs::remove_file(&tmp);
            Err(e)
        }
    }
}

/// `YYYY-MM-DD` and `…Z`, from the system clock, without pulling `chrono` in
/// for two format strings. The record's timestamps are read by a human and by
/// `record.py`'s ISO parser; both want UTC with a `Z`.
pub fn now_iso() -> String {
    let (y, mo, d, h, mi, s) = civil_from_unix(unix_now());
    format!("{y:04}-{mo:02}-{d:02}T{h:02}:{mi:02}:{s:02}Z")
}

pub fn today() -> String {
    let (y, mo, d, _, _, _) = civil_from_unix(unix_now());
    format!("{y:04}-{mo:02}-{d:02}")
}

fn unix_now() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

/// Howard Hinnant's `civil_from_days`, the standard shift-to-March algorithm.
/// Valid for any date this program will ever see and correct across leap years
/// and centuries, which a hand-rolled `/ 365` is not.
fn civil_from_unix(secs: i64) -> (i64, u32, u32, u32, u32, u32) {
    let days = secs.div_euclid(86_400);
    let rem = secs.rem_euclid(86_400);
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    let y = if m <= 2 { y + 1 } else { y };
    (
        y,
        m,
        d,
        (rem / 3_600) as u32,
        ((rem % 3_600) / 60) as u32,
        (rem % 60) as u32,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `VORI_HOME` is process-global, so every test that sets it takes this.
    /// Poisoning is irrelevant here — a panicking test has already failed.
    static ENV_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

    struct Scratch {
        dir: PathBuf,
        _guard: std::sync::MutexGuard<'static, ()>,
    }

    impl Scratch {
        fn new(name: &str) -> Self {
            let guard = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
            let dir = std::env::temp_dir().join(format!(
                "vori-firstrun-{}-{}-{}",
                name,
                std::process::id(),
                unix_now()
            ));
            let _ = fs::remove_dir_all(&dir);
            std::env::set_var("VORI_HOME", &dir);
            Self { dir, _guard: guard }
        }
    }

    impl Drop for Scratch {
        fn drop(&mut self) {
            std::env::remove_var("VORI_HOME");
            let _ = fs::remove_dir_all(&self.dir);
        }
    }

    #[test]
    fn home_follows_vori_home_then_dollar_home() {
        let s = Scratch::new("home");
        assert_eq!(home(), s.dir);
        std::env::remove_var("VORI_HOME");
        assert_eq!(home(), user_home().join(".vori"));
    }

    #[test]
    #[cfg(windows)]
    fn user_home_prefers_userprofile_over_home_on_windows() {
        // Matches Python's `ntpath.expanduser` / `Path.home()`, which never
        // reads HOME on Windows at all — Git for Windows sets HOME in every
        // shell it opens, often to a path that is not USERPROFILE (G14).
        let guard = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        let saved_home = std::env::var_os("HOME");
        let saved_profile = std::env::var_os("USERPROFILE");
        std::env::set_var("HOME", r"C:\git-home");
        std::env::set_var("USERPROFILE", r"C:\Users\real");
        assert_eq!(user_home(), PathBuf::from(r"C:\Users\real"));
        match saved_home {
            Some(h) => std::env::set_var("HOME", h),
            None => std::env::remove_var("HOME"),
        }
        match saved_profile {
            Some(p) => std::env::set_var("USERPROFILE", p),
            None => std::env::remove_var("USERPROFILE"),
        }
        drop(guard);
    }

    #[test]
    #[cfg(not(windows))]
    fn user_home_prefers_home_over_userprofile_off_windows() {
        // The counterpart to the Windows test above: off Windows,
        // `posixpath.expanduser` reads HOME first, and this must keep
        // agreeing with it.
        let guard = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        let saved_home = std::env::var_os("HOME");
        let saved_profile = std::env::var_os("USERPROFILE");
        std::env::set_var("HOME", "/tmp/posix-home");
        std::env::set_var("USERPROFILE", "/tmp/win-home");
        assert_eq!(user_home(), PathBuf::from("/tmp/posix-home"));
        match saved_home {
            Some(h) => std::env::set_var("HOME", h),
            None => std::env::remove_var("HOME"),
        }
        match saved_profile {
            Some(p) => std::env::set_var("USERPROFILE", p),
            None => std::env::remove_var("USERPROFILE"),
        }
        drop(guard);
    }

    #[test]
    fn missing_record_is_none_and_ensure_home_makes_it_0700() {
        let s = Scratch::new("missing");
        assert!(load().unwrap().is_none());
        let dir = ensure_home().unwrap();
        assert_eq!(dir, s.dir);
        assert!(dir.is_dir());
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(&dir).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o700, "home must be owner-only");
        }
    }

    #[test]
    fn save_is_atomic_0600_and_round_trips() {
        let _s = Scratch::new("save");
        let mut rec = FirstRunRecord::default();
        rec.agreement.version = "1".into();
        rec.agreement.sha256 = "abc".into();
        rec.agreement.accepted_at = Some(now_iso());
        rec.reporting.enabled = true;
        save(&rec).unwrap();

        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(record_path()).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600);
        }
        // no temp file left behind
        let leftovers: Vec<_> = fs::read_dir(home())
            .unwrap()
            .filter_map(|e| e.ok())
            .map(|e| e.file_name().to_string_lossy().to_string())
            .filter(|n| n.contains("tmp"))
            .collect();
        assert!(leftovers.is_empty(), "left {leftovers:?}");

        let back = load().unwrap().unwrap();
        assert!(back.accepted());
        assert!(!back.completed());
        assert_eq!(back.agreement.sha256, "abc");
        assert!(back.reporting.enabled);
    }

    #[test]
    fn unknown_fields_survive_a_rewrite() {
        let _s = Scratch::new("extra");
        ensure_home().unwrap();
        fs::write(
            record_path(),
            r#"{"schema":1,"agreement":{"version":"1","sha256":"a","accepted_at":"t"},
                "steps":{"prereqs":"done"},"imports":["i1"],"scan_roots":["/tmp/p"],
                "pending_engine":"claude"}"#,
        )
        .unwrap();
        let mut rec = load().unwrap().unwrap();
        rec.agreement.version = "2".into();
        save(&rec).unwrap();

        let raw: Value = serde_json::from_str(&fs::read_to_string(record_path()).unwrap()).unwrap();
        assert_eq!(raw["imports"][0], "i1");
        assert_eq!(raw["scan_roots"][0], "/tmp/p");
        assert_eq!(raw["pending_engine"], "claude");
        assert_eq!(raw["steps"]["prereqs"], "done");
        assert_eq!(raw["agreement"]["version"], "2");
    }

    #[test]
    fn corrupt_record_is_set_aside_not_read() {
        let _s = Scratch::new("corrupt");
        ensure_home().unwrap();
        fs::write(record_path(), "{not json").unwrap();
        assert!(load().unwrap().is_none());
        assert!(!record_path().exists());
        let aside: Vec<_> = fs::read_dir(home())
            .unwrap()
            .filter_map(|e| e.ok())
            .map(|e| e.file_name().to_string_lossy().to_string())
            .filter(|n| n.starts_with("first-run.json.bad-"))
            .collect();
        assert_eq!(aside.len(), 1, "expected one set-aside file, got {aside:?}");
    }

    #[test]
    fn declined_only_record_is_not_accepted() {
        let _s = Scratch::new("declined");
        ensure_home().unwrap();
        fs::write(
            record_path(),
            r#"{"schema":1,"agreement":{"version":"1","declined_at":"2026-09-16T00:00:00Z"}}"#,
        )
        .unwrap();
        let rec = load().unwrap().unwrap();
        assert!(!rec.accepted());
        assert_eq!(rec.agreement.declined_at.as_deref(), Some("2026-09-16T00:00:00Z"));
    }

    #[test]
    fn civil_date_matches_known_instants() {
        assert_eq!(civil_from_unix(0), (1970, 1, 1, 0, 0, 0));
        // 2026-09-16T12:34:56Z
        assert_eq!(civil_from_unix(1_789_562_096), (2026, 9, 16, 12, 34, 56));
        // a leap day
        assert_eq!(civil_from_unix(1_709_164_800), (2024, 2, 29, 0, 0, 0));
    }
}
