// The version-agreement gate (updates-and-distribution design §1.3).
//
// `vori/__init__.py` is the one version of record; `Cargo.toml`'s copy is
// written from it by `scripts/sync_version.py`. This is the gate that
// actually catches a disagreement, because it fires no matter how the
// build was started — `cargo build`, `pnpm tauri build`, or an IDE — and
// `tauri.conf.json` has no `beforeBuildCommand`, so nothing else in the
// Tauri path would run a checker.
//
// It lives in its own file, `include!`d by `build.rs`, so the decision
// logic can be compiled and exercised on its own:
//
//     rustc --test version_check.rs && ./version_check
//
// which is what `scripts/test_build_rs_version.py` does. A build script's
// own `#[cfg(test)]` module is never compiled into the build, so the
// tests below cost the real build nothing.
//
// No `regex` crate: this is one line of one file with a fixed shape, and
// a build-dependency that has to be compiled before every build is a poor
// trade for a substring search.

/// What the Python source of record says relative to what Cargo thinks.
#[derive(Debug, PartialEq, Eq)]
pub enum Verdict {
    /// The two agree. The only outcome that lets a build proceed quietly.
    Agrees,
    /// There is no `vori/__init__.py` to compare against. A Rust-only
    /// checkout — a source tarball with no `vori/` directory — is a
    /// legitimate state, so this is a `cargo:warning`, never a panic.
    NoSource,
    /// The file is there but carries no `__version__`. Not a legitimate
    /// state: something is wrong with the tree, and building anyway would
    /// produce an artefact whose version nothing vouched for.
    Unparseable,
    /// The two disagree. Both values are carried so the panic can name
    /// them — "they differ" without the numbers is a message that makes
    /// the reader go and look.
    Disagrees { python: String, cargo: String },
}

/// `__version__ = "0.1.0"` → `Some("0.1.0")`.
///
/// Accepts either quote style and any spacing around the `=`, because
/// that is what a Python file is allowed to look like. Anything else in
/// the file is ignored; the first assignment wins, matching how Python
/// itself would resolve a duplicate.
pub fn parse_version(text: &str) -> Option<String> {
    for line in text.lines() {
        let line = line.trim();
        if !line.starts_with("__version__") {
            continue;
        }
        let rest = match line.split_once('=') {
            Some((lhs, rhs)) if lhs.trim() == "__version__" => rhs.trim(),
            _ => continue,
        };
        let quote = match rest.chars().next() {
            Some(c @ ('"' | '\'')) => c,
            _ => continue,
        };
        if let Some(end) = rest[1..].find(quote) {
            return Some(rest[1..1 + end].to_string());
        }
    }
    None
}

/// `source` is `None` when `vori/__init__.py` could not be read at all.
pub fn verdict(source: Option<&str>, cargo_version: &str) -> Verdict {
    let text = match source {
        None => return Verdict::NoSource,
        Some(t) => t,
    };
    match parse_version(text) {
        None => Verdict::Unparseable,
        Some(python) if python == cargo_version => Verdict::Agrees,
        Some(python) => Verdict::Disagrees {
            python,
            cargo: cargo_version.to_string(),
        },
    }
}

/// The sentence a person reads when the build stops. It names both
/// values and the one command that fixes it.
pub fn refusal(python: &str, cargo: &str) -> String {
    format!(
        "version disagreement: vori/__init__.py says {python:?} but \
         vori-desktop/src-tauri/Cargo.toml says {cargo:?}. \
         vori/__init__.py is the one version of record — run \
         `python scripts/sync_version.py` from the repo root and build again."
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_the_real_shape() {
        assert_eq!(parse_version("__version__ = \"0.1.0\"\n").as_deref(),
                   Some("0.1.0"));
    }

    #[test]
    fn parses_single_quotes_and_odd_spacing() {
        assert_eq!(parse_version("__version__='2.0.0-rc.1'").as_deref(),
                   Some("2.0.0-rc.1"));
        assert_eq!(parse_version("__version__   =   \"9.9.9\"  # why not")
                       .as_deref(),
                   Some("9.9.9"));
    }

    #[test]
    fn ignores_everything_that_is_not_the_assignment() {
        let text = "\"\"\"docstring mentioning __version__ = \\\"1.2.3\\\"\
                    \"\"\"\nimport os\n__version__ = \"0.4.2\"\n";
        assert_eq!(parse_version(text).as_deref(), Some("0.4.2"));
        assert_eq!(parse_version("__version_info__ = (0, 1, 0)\n"), None);
    }

    #[test]
    fn agreement_is_the_quiet_case() {
        assert_eq!(verdict(Some("__version__ = \"0.1.0\""), "0.1.0"),
                   Verdict::Agrees);
    }

    #[test]
    fn a_missing_source_is_not_a_failure() {
        // A source tarball with no `vori/` directory is a legitimate
        // state: `cargo:warning`, not a panic.
        assert_eq!(verdict(None, "0.1.0"), Verdict::NoSource);
    }

    #[test]
    fn a_file_with_no_version_is_a_failure() {
        assert_eq!(verdict(Some("import os\n"), "0.1.0"),
                   Verdict::Unparseable);
    }

    #[test]
    fn disagreement_carries_both_values() {
        assert_eq!(
            verdict(Some("__version__ = \"0.2.0\""), "0.1.0"),
            Verdict::Disagrees { python: "0.2.0".into(), cargo: "0.1.0".into() }
        );
    }

    #[test]
    fn the_refusal_names_both_values() {
        let msg = refusal("0.2.0", "0.1.0");
        assert!(msg.contains("0.2.0"), "{msg}");
        assert!(msg.contains("0.1.0"), "{msg}");
        assert!(msg.contains("sync_version.py"), "{msg}");
    }
}
