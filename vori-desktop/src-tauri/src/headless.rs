//! Headless launch (VS Code design §2.2–§2.3, T5): argument and deep-link
//! parsing, the env plan a headless engine needs, and the single-instance
//! "when do we show the window" decision, plus `run/app.json` (§2.2 #1).
//!
//! Everything the launch *decides* lives here as pure functions — no
//! `AppHandle`, no process spawn, no clock — so the parsing and the env
//! plan are unit-testable without Tauri's runtime. `lib.rs` wires the
//! results into the window, the tray and the supervisor's `Config`.

use std::io;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

/// What a launch — or a relaunch handed to the already-running instance —
/// asked for.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct LaunchIntent {
    pub headless: bool,
}

/// `--headless` in a process's own argv, or in the argv a second launch
/// hands the running instance through the single-instance plugin.
/// `args[0]` is the binary path in both cases and is skipped, matching
/// `std::env::args()`.
pub fn parse_args<S: AsRef<str>>(args: &[S]) -> LaunchIntent {
    LaunchIntent {
        headless: args.iter().skip(1).any(|a| a.as_ref() == "--headless"),
    }
}

/// `ginu://start`, with an optional `headless=1` query parameter (§2.2 #2).
///
/// `None` means "not this link at all" — junk, another scheme, a `vori://`
/// URL that isn't `start` — so a caller can tell "not for us" apart from
/// "for us, just not headless" (`Some(LaunchIntent { headless: false })`,
/// which a bare `ginu://start` or `ginu://start?foo=bar` both produce).
pub fn parse_deep_link(url: &str) -> Option<LaunchIntent> {
    let rest = url.strip_prefix("ginu://start")?;
    if rest.is_empty() {
        return Some(LaunchIntent { headless: false });
    }
    let query = rest.strip_prefix('?')?;
    let headless = query.split('&').any(|pair| pair == "headless=1");
    Some(LaunchIntent { headless })
}

/// Reads *either* shape a launch's argv can carry: a plain `--headless`
/// flag, or (Windows and Linux, where opening a `vori://` link re-execs the
/// binary with the URL as a CLI argument — the deep-link plugin's own
/// README) an embedded `ginu://start?headless=1`. macOS never puts the URL
/// in argv at all; `lib.rs` folds in `on_open_url`/`get_current` separately
/// for that platform. Used both for this process's own `std::env::args()`
/// and for the argv the single-instance callback hands the running
/// instance on a second launch.
pub fn intent_from_args<S: AsRef<str>>(args: &[S]) -> LaunchIntent {
    let mut headless = parse_args(args).headless;
    if !headless {
        headless = args
            .iter()
            .skip(1)
            .filter_map(|a| parse_deep_link(a.as_ref()))
            .any(|i| i.headless);
    }
    LaunchIntent { headless }
}

/// §2.3: the two env vars a headless engine needs, and none otherwise. A
/// normal launch must carry neither — the engine's own headless detection
/// (`CFG.HEADLESS`, T2) reads their *absence*, not a `=0` it has to
/// interpret two ways.
pub fn env_plan(intent: LaunchIntent) -> Vec<(&'static str, &'static str)> {
    if intent.headless {
        vec![("VORI_LOCAL_AUDIO", "0"), ("VORI_HEADLESS", "1")]
    } else {
        Vec::new()
    }
}

/// The inverse of `env_plan` (§2.3's "Turn on voice", T7): what a headless
/// engine's `extra_env` becomes once the audio env is restored — everything
/// that was there, minus the headless pair, nothing added. A pure filter
/// rather than "return the empty plan" because `extra_env` is one field for
/// "whatever this launch decided", and a future addition to it (unrelated to
/// headless) must survive a voice restart rather than being silently
/// dropped alongside the two keys this function actually owns.
pub fn voice_restart_env(current: &[(String, String)]) -> Vec<(String, String)> {
    current
        .iter()
        .filter(|(k, _)| k != "VORI_LOCAL_AUDIO" && k != "VORI_HEADLESS")
        .cloned()
        .collect()
}

/// The single-instance callback's whole policy (§2.2's "who opens first"
/// table, T5): show the window only when the *second* launch was not
/// itself headless. Two headless launches racing — a stale extension probe
/// while a headless engine is already up — must never pop a window nobody
/// asked for; a normal launch (or a `ginu://start` with no `headless=1`)
/// always does.
pub fn should_show_on_relaunch(relaunch: LaunchIntent) -> bool {
    !relaunch.headless
}

// ---------------------------------------------------------------------------
// run/app.json (§2.2 #1)
// ---------------------------------------------------------------------------

/// `{path, version}` — what the extension reads to launch this exact build
/// headless without going through the deep link (§2.2). Its *absence* is
/// also how the extension tells "vori was never set up here" from "set up,
/// just not running right now" (§6.1), so — unlike `run/engine.json`
/// (T4, tied to one process's life) — this file is written on every launch
/// and never removed on exit.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AppJson {
    pub path: String,
    pub version: String,
}

pub fn app_json_path(home: &Path) -> PathBuf {
    home.join("run").join("app.json")
}

/// Atomic write: a temp file in the same directory, then `rename`, the same
/// shape `firstrun::save` uses for `first-run.json`. Not chmod'd — a
/// binary path and a version number carry nothing sensitive, matching
/// `run/engine.json`'s own plain `write_json_atomic` on the Python side.
///
/// Degrade, never crash (design's own law): the caller logs a failure and
/// keeps starting. A missing `app.json` costs the extension its fast path
/// to the installed binary; it still has the deep link (§2.2 #2).
pub fn write_app_json(home: &Path, record: &AppJson) -> io::Result<()> {
    let dir = home.join("run");
    std::fs::create_dir_all(&dir)?;
    let path = app_json_path(home);
    let tmp = dir.join(format!(".app.json.tmp-{}", std::process::id()));
    let body = serde_json::to_string_pretty(record)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    std::fs::write(&tmp, body.as_bytes())?;
    match std::fs::rename(&tmp, &path) {
        Ok(()) => Ok(()),
        Err(e) => {
            let _ = std::fs::remove_file(&tmp);
            Err(e)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn scratch(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "vori-headless-test-{name}-{}-{}",
            std::process::id(),
            name.len()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        dir
    }

    // -- parse_args -----------------------------------------------------

    #[test]
    fn parse_args_finds_the_headless_flag_and_ignores_argv0() {
        assert!(!parse_args(&["ginu"]).headless);
        assert!(parse_args(&["ginu", "--headless"]).headless);
        // argv[0] happening to equal the flag must not count.
        assert!(!parse_args(&["--headless"]).headless);
    }

    #[test]
    fn parse_args_ignores_junk_flags() {
        assert!(!parse_args(&["ginu", "--verbose", "-h", "headless"]).headless);
    }

    #[test]
    fn parse_args_finds_the_flag_among_others() {
        assert!(parse_args(&["ginu", "--verbose", "--headless", "--foo"]).headless);
    }

    // -- parse_deep_link --------------------------------------------------

    #[test]
    fn parse_deep_link_reads_headless_equals_one() {
        assert_eq!(
            parse_deep_link("ginu://start?headless=1"),
            Some(LaunchIntent { headless: true })
        );
    }

    #[test]
    fn parse_deep_link_a_non_headless_link_is_some_false() {
        assert_eq!(
            parse_deep_link("ginu://start"),
            Some(LaunchIntent { headless: false })
        );
        assert_eq!(
            parse_deep_link("ginu://start?tab=parser"),
            Some(LaunchIntent { headless: false })
        );
    }

    #[test]
    fn parse_deep_link_reads_headless_among_other_params() {
        assert_eq!(
            parse_deep_link("ginu://start?tab=parser&headless=1"),
            Some(LaunchIntent { headless: true })
        );
    }

    #[test]
    fn parse_deep_link_rejects_junk() {
        assert_eq!(parse_deep_link(""), None);
        assert_eq!(parse_deep_link("not a url"), None);
        assert_eq!(parse_deep_link("https://ginu.ai/start?headless=1"), None);
        assert_eq!(parse_deep_link("vori://other?headless=1"), None);
        // A prefix match on the scheme+path that isn't actually `start`.
        assert_eq!(parse_deep_link("ginu://starting"), None);
    }

    // -- intent_from_args ---------------------------------------------------

    #[test]
    fn intent_from_args_reads_the_flag() {
        assert!(intent_from_args(&["ginu", "--headless"]).headless);
        assert!(!intent_from_args(&["ginu"]).headless);
    }

    #[test]
    fn intent_from_args_reads_an_embedded_deep_link() {
        assert!(intent_from_args(&["ginu", "ginu://start?headless=1"]).headless);
    }

    #[test]
    fn intent_from_args_a_non_headless_deep_link_is_not_headless() {
        assert!(!intent_from_args(&["ginu", "ginu://start"]).headless);
    }

    #[test]
    fn intent_from_args_ignores_junk() {
        assert!(!intent_from_args(&["ginu", "--verbose", "not-a-url"]).headless);
    }

    // -- env_plan -------------------------------------------------------

    #[test]
    fn env_plan_headless_adds_exactly_the_two_vars() {
        let plan = env_plan(LaunchIntent { headless: true });
        assert_eq!(
            plan,
            vec![("VORI_LOCAL_AUDIO", "0"), ("VORI_HEADLESS", "1")]
        );
    }

    #[test]
    fn env_plan_normal_adds_nothing() {
        assert!(env_plan(LaunchIntent { headless: false }).is_empty());
    }

    // -- voice_restart_env ------------------------------------------------

    #[test]
    fn voice_restart_env_removes_the_headless_pair() {
        let current = vec![
            ("VORI_LOCAL_AUDIO".to_string(), "0".to_string()),
            ("VORI_HEADLESS".to_string(), "1".to_string()),
        ];
        assert!(voice_restart_env(&current).is_empty());
    }

    #[test]
    fn voice_restart_env_leaves_other_vars_alone() {
        let current = vec![
            ("VORI_LOCAL_AUDIO".to_string(), "0".to_string()),
            ("SOMETHING_ELSE".to_string(), "keep".to_string()),
            ("VORI_HEADLESS".to_string(), "1".to_string()),
        ];
        assert_eq!(
            voice_restart_env(&current),
            vec![("SOMETHING_ELSE".to_string(), "keep".to_string())]
        );
    }

    #[test]
    fn voice_restart_env_is_a_no_op_on_a_normal_config() {
        assert!(voice_restart_env(&[]).is_empty());
    }

    // -- should_show_on_relaunch --------------------------------------------

    #[test]
    fn a_headless_relaunch_never_shows_the_window() {
        assert!(!should_show_on_relaunch(LaunchIntent { headless: true }));
    }

    #[test]
    fn a_normal_relaunch_shows_the_window() {
        assert!(should_show_on_relaunch(LaunchIntent { headless: false }));
    }

    // -- app.json ---------------------------------------------------------

    #[test]
    fn app_json_round_trips_atomically() {
        let home = scratch("appjson");
        let record = AppJson {
            path: "/Applications/Ginu.app".to_string(),
            version: "0.9.0".to_string(),
        };
        write_app_json(&home, &record).unwrap();
        let raw = std::fs::read_to_string(app_json_path(&home)).unwrap();
        let read_back: AppJson = serde_json::from_str(&raw).unwrap();
        assert_eq!(read_back, record);
        // No leftover temp file.
        let leftovers: Vec<_> = std::fs::read_dir(home.join("run"))
            .unwrap()
            .filter_map(|e| e.ok())
            .filter(|e| e.file_name().to_string_lossy().starts_with(".app.json.tmp"))
            .collect();
        assert!(leftovers.is_empty(), "temp file was not cleaned up");
        let _ = std::fs::remove_dir_all(&home);
    }

    #[test]
    fn app_json_serializes_with_the_documented_field_names() {
        let record = AppJson {
            path: "/x".to_string(),
            version: "1.0.0".to_string(),
        };
        let body = serde_json::to_value(&record).unwrap();
        assert_eq!(body["path"], "/x");
        assert_eq!(body["version"], "1.0.0");
    }
}
