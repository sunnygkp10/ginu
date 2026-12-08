"""Whether a newer vori exists, and saying so quietly.

A small package rather than a file, because it has three distinct jobs
(updates-and-distribution design §2.2):

    check.py   the fetch, the SemVer comparison, the local.json cache,
               the trigger callback, the on-demand entry
    pen.py     the single `updates` slice writer
    acts.py    the acts, registered from `vori/session.py`

The Python session owns the check, the cadence, the cache and the policy;
the Rust/Tauri side owns verification, download and install. That split is
§2.1's decision and its reasons are worth keeping to hand: the daily clock
already exists and is shared (`vori/triggers.py`), the answer becomes state
so the phone at `/r/<token>` sees the same truth as the desktop webview, the
dismissal and the setting belong beside their siblings in `~/.vori/local.json`
and the vault, and the webview cannot reach the API host at all without
widening a CSP that deliberately lets the UI talk to nothing but localhost.
"""
