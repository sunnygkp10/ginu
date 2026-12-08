//! Headless idle-exit (VS Code design §2.4, T8): the pure predicate a
//! never-shown headless app uses to decide when 15 quiet minutes have
//! passed, the timer that tracks those minutes, and the Quit-confirm text
//! for when a VS Code client is connected.
//!
//! Everything here is a pure function of a parsed `/health` body (or a
//! caller-supplied clock) — no socket, no `AppHandle`, no
//! `Instant::now()` — so the predicate and the timer are unit-testable
//! without a running engine or a real 15-minute wait. `supervisor.rs` owns
//! the actual `/health` probe (`idle_health`, alongside `engine_health` and
//! `session_answers`); `lib.rs` wires the result into a polling loop and the
//! tray/menu Quit handlers.

use std::time::{Duration, Instant};

/// The fields of §2.5's `/health` body that §2.4's idle-exit condition and
/// Quit confirm read. Reduced from the surrounding `serde_json::Value` down
/// to plain `i64`/`bool` so `is_idle` below is a total, panic-free function
/// of a handful of small values instead of a JSON tree.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct HealthSnapshot {
    pub clients_window: i64,
    pub clients_browser: i64,
    pub clients_vscode: i64,
    pub clients_phone: i64,
    pub lanes_live: i64,
    pub ide_busy: i64,
    pub ide_subagents: i64,
    pub dreamer_pending: bool,
}

impl HealthSnapshot {
    /// §2.4's first requirement: `health.clients` all zero. Every client
    /// kind, not just VS Code — a browser tab or the phone still connected
    /// is exactly as much "someone is using this" as a VS Code window is.
    /// The exception is `clients.window` while the window has never been
    /// shown: a headless launch still creates the hidden main webview, whose
    /// page opens `/ws` as a "window" client. That is the app's own page, not
    /// a user, so it must not hold the app open (`window_shown`).
    fn no_clients(&self, window_shown: bool) -> bool {
        (!window_shown || self.clients_window == 0)
            && self.clients_browser == 0
            && self.clients_vscode == 0
            && self.clients_phone == 0
    }

    /// §2.4's third requirement: no tab mid-turn. A tab with sub-agents
    /// running is mid-turn (§13) even once its own `ide.busy` has gone back
    /// to 0, so both counts have to be zero for this to hold.
    fn no_ide_activity(&self) -> bool {
        self.ide_busy == 0 && self.ide_subagents == 0
    }
}

/// Pulls a `HealthSnapshot` out of a parsed `/health` body. Identity-checked
/// the same way `session_answers`/`engine_health` are (`app == "vori"`) — a
/// stray 200 from something else bound to the port must read as unreadable,
/// never as "everything happens to be zero". Missing or wrong-typed
/// subfields default to zero/false rather than failing the whole parse:
/// `/health`'s shape (§2.5) is fixed and every field read here is always
/// present, so this only ever guards a future field being dropped, not a
/// live gap in today's engine.
pub fn parse_health(body: &serde_json::Value) -> Option<HealthSnapshot> {
    if body.get("app").and_then(|v| v.as_str()) != Some("vori") {
        return None;
    }
    let field = |obj: Option<&serde_json::Value>, key: &str| -> i64 {
        obj.and_then(|o| o.get(key))
            .and_then(|v| v.as_i64())
            .unwrap_or(0)
    };
    let clients = body.get("clients");
    let ide = body.get("ide");
    Some(HealthSnapshot {
        clients_window: field(clients, "window"),
        clients_browser: field(clients, "browser"),
        clients_vscode: field(clients, "vscode"),
        clients_phone: field(clients, "phone"),
        lanes_live: body.get("lanes_live").and_then(|v| v.as_i64()).unwrap_or(0),
        ide_busy: field(ide, "busy"),
        ide_subagents: field(ide, "subagents"),
        dreamer_pending: body
            .get("dreamer_pending")
            .and_then(|v| v.as_bool())
            .unwrap_or(false),
    })
}

/// The whole of §2.4's idle condition, for one instant. `health` is `None`
/// when `/health` could not be read at all — no answer, a non-vori body, a
/// malformed one — and T8's own rule is "degrade, never kill work on missing
/// data", so an unreadable health reads as *not* idle, exactly like any one
/// live requirement failing would. `shown` is `window_ever_shown()`: once
/// the window has been on screen, idle-exit is off for the rest of the
/// process no matter what `/health` reports.
pub fn is_idle(health: Option<HealthSnapshot>, shown: bool) -> bool {
    if shown {
        return false;
    }
    match health {
        None => false,
        Some(h) => {
            h.no_clients(shown) && h.lanes_live == 0 && h.no_ide_activity() && !h.dreamer_pending
        }
    }
}

/// §2.4's 15 minutes. A named constant so the loop (`lib.rs`) and its test
/// below can't drift apart on the number.
pub const IDLE_EXIT_AFTER: Duration = Duration::from_secs(15 * 60);

/// Tracks how long the idle condition has held, across repeated polls. Takes
/// `now` as a parameter on every tick rather than reading `Instant::now()`
/// itself, so a test can drive 15 minutes of "time" with hand-picked
/// instants instead of a real wait; `lib.rs`'s polling loop is the only
/// caller that ever passes it the real clock.
#[derive(Debug, Default)]
pub struct IdleTimer {
    quiet_since: Option<Instant>,
}

impl IdleTimer {
    pub fn new() -> Self {
        Self { quiet_since: None }
    }

    /// One poll. Returns whether the idle condition has now held
    /// continuously for `IDLE_EXIT_AFTER`. Any tick where `is_idle` is false
    /// resets the clock (§2.4: "any of those resets the 15-minute clock"),
    /// so a `/ws` client connecting even briefly pushes the 15 minutes back
    /// to start counting from there.
    pub fn tick(&mut self, health: Option<HealthSnapshot>, shown: bool, now: Instant) -> bool {
        if !is_idle(health, shown) {
            self.quiet_since = None;
            return false;
        }
        let since = *self.quiet_since.get_or_insert(now);
        now.saturating_duration_since(since) >= IDLE_EXIT_AFTER
    }
}

/// §2.4's Quit confirm: asked only when a VS Code client is connected. The
/// app's own window or a plain browser tab quitting vori is unsurprising;
/// VS Code carrying on with the engine suddenly gone is what the confirm
/// exists to catch.
pub fn quit_needs_confirm(clients_vscode: i64) -> bool {
    clients_vscode > 0
}

/// The confirm's body — §2.4's own example text, pluralized on the count.
pub fn quit_confirm_message(clients_vscode: i64) -> String {
    let (window, is_are) = if clients_vscode == 1 {
        ("window", "is")
    } else {
        ("windows", "are")
    };
    format!(
        "{clients_vscode} VS Code {window} {is_are} using Ginu. Quitting stops it there too."
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn quiet() -> HealthSnapshot {
        HealthSnapshot::default()
    }

    // -- is_idle: table test over fake /health values -----------------------

    #[test]
    fn all_quiet_and_never_shown_is_idle() {
        assert!(is_idle(Some(quiet()), false));
    }

    #[test]
    fn a_shown_window_disables_idle_exit_even_when_everything_else_is_quiet() {
        assert!(!is_idle(Some(quiet()), true));
    }

    #[test]
    fn the_hidden_window_own_ws_client_does_not_hold_a_headless_app_open() {
        assert!(is_idle(Some(HealthSnapshot { clients_window: 1, ..quiet() }), false));
    }

    #[test]
    fn headless_with_the_window_client_still_yields_to_every_other_signal() {
        let w = HealthSnapshot { clients_window: 1, ..quiet() };
        for snap in [
            HealthSnapshot { clients_browser: 1, ..w },
            HealthSnapshot { clients_vscode: 1, ..w },
            HealthSnapshot { clients_phone: 1, ..w },
            HealthSnapshot { lanes_live: 1, ..w },
            HealthSnapshot { ide_busy: 1, ..w },
            HealthSnapshot { dreamer_pending: true, ..w },
        ] {
            assert!(!is_idle(Some(snap), false), "{snap:?} should hold it open");
        }
    }

    #[test]
    fn any_non_window_ws_client_holds_it_open() {
        for snap in [
            HealthSnapshot { clients_browser: 1, ..quiet() },
            HealthSnapshot { clients_vscode: 1, ..quiet() },
            HealthSnapshot { clients_phone: 1, ..quiet() },
        ] {
            assert!(!is_idle(Some(snap), false), "{snap:?} should hold it open");
        }
    }

    #[test]
    fn a_live_lane_holds_it_open() {
        let snap = HealthSnapshot { lanes_live: 1, ..quiet() };
        assert!(!is_idle(Some(snap), false));
    }

    #[test]
    fn ide_busy_holds_it_open() {
        let snap = HealthSnapshot { ide_busy: 1, ..quiet() };
        assert!(!is_idle(Some(snap), false));
    }

    #[test]
    fn ide_subagents_holds_it_open_even_with_busy_back_to_zero() {
        let snap = HealthSnapshot { ide_subagents: 1, ..quiet() };
        assert!(!is_idle(Some(snap), false));
    }

    #[test]
    fn dreamer_pending_holds_it_open() {
        let snap = HealthSnapshot { dreamer_pending: true, ..quiet() };
        assert!(!is_idle(Some(snap), false));
    }

    #[test]
    fn unreadable_health_holds_it_open() {
        assert!(!is_idle(None, false));
    }

    // -- parse_health ---------------------------------------------------

    #[test]
    fn parse_health_reads_every_field_of_the_documented_shape() {
        let body = serde_json::json!({
            "app": "vori",
            "clients": {"window": 1, "browser": 2, "vscode": 3, "phone": 4},
            "lanes_live": 5,
            "ide": {"tabs": 9, "live": 8, "busy": 6, "subagents": 7},
            "dreamer_pending": true,
        });
        assert_eq!(
            parse_health(&body),
            Some(HealthSnapshot {
                clients_window: 1,
                clients_browser: 2,
                clients_vscode: 3,
                clients_phone: 4,
                lanes_live: 5,
                ide_busy: 6,
                ide_subagents: 7,
                dreamer_pending: true,
            })
        );
    }

    #[test]
    fn parse_health_rejects_a_non_vori_body() {
        let body = serde_json::json!({"clients": {"vscode": 1}});
        assert_eq!(parse_health(&body), None);
    }

    #[test]
    fn parse_health_defaults_missing_subfields_to_zero_and_false() {
        let body = serde_json::json!({"app": "vori"});
        assert_eq!(parse_health(&body), Some(HealthSnapshot::default()));
    }

    // -- IdleTimer: the clock resets on activity, fires only after 15 min ---

    #[test]
    fn the_timer_does_not_fire_before_fifteen_minutes() {
        let mut timer = IdleTimer::new();
        let t0 = Instant::now();
        assert!(!timer.tick(Some(quiet()), false, t0));
        assert!(!timer.tick(Some(quiet()), false, t0 + Duration::from_secs(14 * 60 + 59)));
    }

    #[test]
    fn the_timer_fires_once_fifteen_idle_minutes_have_elapsed() {
        let mut timer = IdleTimer::new();
        let t0 = Instant::now();
        assert!(!timer.tick(Some(quiet()), false, t0));
        assert!(timer.tick(Some(quiet()), false, t0 + IDLE_EXIT_AFTER));
    }

    #[test]
    fn activity_resets_the_clock() {
        let mut timer = IdleTimer::new();
        let t0 = Instant::now();
        assert!(!timer.tick(Some(quiet()), false, t0));
        // 14m59s quiet, then one busy tick right before the original deadline.
        let interruption = t0 + Duration::from_secs(14 * 60 + 59);
        assert!(!timer.tick(
            Some(HealthSnapshot { lanes_live: 1, ..quiet() }),
            false,
            interruption
        ));
        // The old (un-reset) clock would have fired by now; it must not.
        let resumed_quiet_at = t0 + IDLE_EXIT_AFTER;
        assert!(!timer.tick(Some(quiet()), false, resumed_quiet_at));
        // A fresh IDLE_EXIT_AFTER counted from the tick that restarted the
        // clock (not from `t0`, and not from `interruption`) does fire.
        assert!(timer.tick(Some(quiet()), false, resumed_quiet_at + IDLE_EXIT_AFTER));
    }

    #[test]
    fn a_window_shown_mid_countdown_cancels_it_for_good() {
        let mut timer = IdleTimer::new();
        let t0 = Instant::now();
        assert!(!timer.tick(Some(quiet()), false, t0));
        assert!(!timer.tick(Some(quiet()), true, t0 + Duration::from_secs(60)));
        // Even past the original deadline, `shown` keeps it from firing.
        assert!(!timer.tick(Some(quiet()), true, t0 + IDLE_EXIT_AFTER));
    }

    // -- Quit confirm -----------------------------------------------------

    #[test]
    fn no_confirm_needed_with_no_vscode_clients() {
        assert!(!quit_needs_confirm(0));
    }

    #[test]
    fn confirm_needed_with_a_vscode_client() {
        assert!(quit_needs_confirm(1));
    }

    #[test]
    fn confirm_message_is_singular_for_one() {
        assert_eq!(
            quit_confirm_message(1),
            "1 VS Code window is using Ginu. Quitting stops it there too."
        );
    }

    #[test]
    fn confirm_message_is_plural_for_more_than_one() {
        assert_eq!(
            quit_confirm_message(3),
            "3 VS Code windows are using Ginu. Quitting stops it there too."
        );
    }
}
