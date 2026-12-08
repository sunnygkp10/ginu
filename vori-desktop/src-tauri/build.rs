// The version-agreement gate runs before tauri's own build step, so a
// disagreeing tree fails at `cargo` regardless of how the build was
// started (updates-and-distribution design §1.3). The decision logic is
// in `version_check.rs` so it can be unit-tested on its own; this file
// only does the I/O and the exit.
include!("version_check.rs");
include!("legal_check.rs");

use std::path::{Path, PathBuf};

/// The agreement and privacy hashes the page is allowed to record.
///
/// onboarding design §2.4: the gate writes a record saying "this text was
/// accepted", and the only thing that makes that record mean anything is that
/// the hash in it is the hash of the text this build actually shipped. So the
/// manifest is compiled *into* the shell here, and `accept_agreement` refuses a
/// hash it does not recognise — the same idea as Claude's `--yes=<digest>`. A
/// page that has been tampered with cannot record an acceptance of terms
/// nobody has seen.
///
/// The file is vori-web's (`legal/legal.json`, written by onboarding Phase 2
/// and checked by `pnpm lint`'s `lint-legal.mjs`). When it is absent — which it
/// is until that lands — the variable is empty and the gate refuses to record
/// anything, loudly, rather than accepting whatever it is handed.
fn legal_path() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("vori-web")
        .join("src")
        .join("screens")
        .join("onboarding")
        .join("legal")
        .join("legal.json")
}

/// `vori-web/dist`, the bundle `tauri build` embeds, two levels up from
/// `vori-desktop/src-tauri`. Resolved from the manifest dir like
/// `source_path()`, not from the cwd, so the gate reads the same tree
/// whichever directory the build was started in.
fn dist_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("vori-web")
        .join("dist")
}

/// The text of every script under `dist/assets`, joined — or `None` when
/// there is no bundle. The legal manifest is imported by the gate page and
/// lands in whichever chunk Vite puts it in; reading them all costs a few
/// megabytes once per build and never guesses the chunk name.
fn bundle_scripts(dist: &Path) -> Option<String> {
    let assets = dist.join("assets");
    let entries = std::fs::read_dir(&assets).ok()?;
    let mut joined = String::new();
    let mut any = false;
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|e| e.to_str()) == Some("js") {
            if let Ok(text) = std::fs::read_to_string(&path) {
                joined.push_str(&text);
                joined.push('\n');
                any = true;
            }
        }
    }
    any.then_some(joined)
}

/// The agreement the page offers must be the one the shell will record —
/// see `legal_check.rs` for why a stale `dist` locks the user out.
fn check_dist_matches_legal(legal_json: Option<&str>) {
    let dist = dist_dir();
    // A rebuilt bundle renames its chunks, so index.html changes with it.
    println!("cargo:rerun-if-changed={}", dist.join("index.html").display());
    let scripts = bundle_scripts(&dist);
    match dist_verdict(legal_json, scripts.as_deref()) {
        DistVerdict::Agrees | DistVerdict::NoLegal => {}
        DistVerdict::NoDist => println!(
            "cargo:warning=no web bundle at {} — skipping the agreement \
             check between page and shell. `tauri dev` serves from Vite and \
             does not need one; `tauri build` will refuse without one.",
            dist.display()
        ),
        DistVerdict::Disagrees { missing } => panic!("{}", dist_refusal(&missing)),
    }
}

/// `vori/__init__.py`, two levels up from `vori-desktop/src-tauri`.
fn source_path() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("vori")
        .join("__init__.py")
}

fn check_version() {
    let path = source_path();
    // Re-run when the version of record moves, not only when this file
    // does — otherwise the first build after a version bump is the one
    // build that never checks.
    println!("cargo:rerun-if-changed={}", path.display());

    let source = std::fs::read_to_string(&path).ok();
    match verdict(source.as_deref(), env!("CARGO_PKG_VERSION")) {
        Verdict::Agrees => {}
        Verdict::NoSource => println!(
            "cargo:warning=no {} — skipping the version-agreement check. \
             A Rust-only checkout cannot verify its version against the \
             Python source of record.",
            path.display()
        ),
        Verdict::Unparseable => panic!(
            "{} exists but carries no `__version__` assignment. It is the \
             one version of record; a build that cannot read it would \
             produce an artefact whose version nothing vouched for.",
            path.display()
        ),
        Verdict::Disagrees { python, cargo } => panic!("{}", refusal(&python, &cargo)),
    }
}

fn embed_legal_manifest() {
    let path = legal_path();
    println!("cargo:rerun-if-changed={}", path.display());
    let raw = std::fs::read_to_string(&path).unwrap_or_default();
    check_dist_matches_legal(Some(raw.as_str()));
    // `cargo:rustc-env` is line-oriented, so the value cannot contain a
    // newline. JSON does not need them: no string literal in a well-formed
    // document contains a raw newline, so stripping them is lossless here.
    let one_line: String = raw.chars().filter(|c| *c != '\n' && *c != '\r').collect();
    println!("cargo:rustc-env=VORI_LEGAL_JSON={one_line}");
}

fn main() {
    // Version agreement first: a tree whose versions disagree should fail
    // before it does any other work, so the failure names the real problem.
    check_version();
    embed_legal_manifest();
    tauri_build::build()
}
