// The two-halves gate for the agreement text (onboarding design §2.4).
// `accept_agreement` refuses a hash the binary does not recognise, and the
// hashes the page sends come from `legal/legal.json` *as compiled into the
// web bundle*. The binary's copy comes from the same file, but at a
// different moment: `build.rs` reads it when cargo runs, while the bundle
// under `vori-web/dist` is whatever `pnpm build` last wrote. There is no
// `beforeBuildCommand`, so nothing keeps the two in step — and a `tauri
// build` over a stale `dist` ships an app whose gate can never be passed:
// the page offers one agreement, the shell holds another, and the person
// is locked out of an app that is otherwise fine (0.3.4).
//
// This catches that at build time, where the fix is one command, instead
// of at the gate, where there is none. Same shape as `version_check.rs`:
// pure decision logic here, `include!`d by `build.rs`, unit-tested with
//
//     rustc --test legal_check.rs && ./legal_check
//
// which `scripts/test_build_rs_version.py` does.

/// Whether the web bundle carries the same agreement the binary will.
#[derive(Debug, PartialEq, Eq)]
pub enum DistVerdict {
    /// Every hash in `legal.json` appears in the bundle's JavaScript.
    Agrees,
    /// No `legal.json` — the state of a tree before onboarding Phase 2, or
    /// a stripped checkout. The binary embeds nothing, the gate refuses
    /// everything, and there is nothing to compare. Not this gate's problem.
    NoLegal,
    /// No `dist` to inspect. `tauri dev` serves from Vite and never reads
    /// it; `tauri build` fails on its own without one. A warning, never a
    /// panic.
    NoDist,
    /// Some hash the binary will insist on is nowhere in the bundle, so the
    /// gate the page shows cannot be accepted by the shell behind it.
    Disagrees { missing: Vec<String> },
}

/// Every `"sha256": "<64 hex>"` value in the manifest, in document order.
///
/// A substring walk rather than a JSON parser: the file has a fixed shape
/// written by our own tooling, and a build-dependency that compiles before
/// every build is a poor trade for finding two quoted strings.
pub fn manifest_hashes(legal_json: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut rest = legal_json;
    while let Some(at) = rest.find("\"sha256\"") {
        rest = &rest[at + "\"sha256\"".len()..];
        // `: "` with any spacing, then the value up to the closing quote.
        let after_colon = match rest.find(':') {
            Some(c) => &rest[c + 1..],
            None => break,
        };
        let open = match after_colon.find('"') {
            Some(q) => &after_colon[q + 1..],
            None => break,
        };
        let close = match open.find('"') {
            Some(q) => q,
            None => break,
        };
        let value = &open[..close];
        if value.len() == 64 && value.chars().all(|c| c.is_ascii_hexdigit()) {
            out.push(value.to_string());
        }
        rest = &open[close..];
    }
    out
}

/// The verdict, given the manifest (if any) and the concatenated text of
/// the bundle's scripts (if any). Order of the checks matters only in that
/// a missing manifest is answered before a missing dist: with no manifest
/// there is nothing a dist could agree or disagree with.
pub fn dist_verdict(legal_json: Option<&str>, bundle_js: Option<&str>) -> DistVerdict {
    let legal = match legal_json {
        Some(l) if !l.trim().is_empty() => l,
        _ => return DistVerdict::NoLegal,
    };
    let js = match bundle_js {
        Some(j) => j,
        None => return DistVerdict::NoDist,
    };
    let missing: Vec<String> = manifest_hashes(legal)
        .into_iter()
        .filter(|h| !js.contains(h.as_str()))
        .collect();
    if missing.is_empty() {
        DistVerdict::Agrees
    } else {
        DistVerdict::Disagrees { missing }
    }
}

/// The panic text. Names the hashes so the reader can grep for them, and
/// the one command that puts the bundle back in step.
pub fn dist_refusal(missing: &[String]) -> String {
    format!(
        "vori-web/dist was built from a different legal/legal.json than this \
         binary embeds. The bundle under dist/assets has none of: {}. An app \
         built from this tree would show one agreement and refuse to record \
         it (\"not the one this build ships\"), locking the user out at the \
         gate. Rebuild the web bundle first:\n\n    pnpm --dir vori-web build\n\n\
         then build the shell again.",
        missing.join(", ")
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    const A: &str = "5372ad352c990e34ae31de073ea0216bbb4fe409dfecfead631077bb2c8751bd";
    const B: &str = "e9cd267fa85e34aefd7210b83d8fd43571ed789672557134fa7c3e97196913b3";

    fn manifest(terms: &str, privacy: &str) -> String {
        format!(
            "{{\n  \"terms\": {{ \"version\": \"2\", \"status\": \"effective\", \"sha256\": \"{terms}\" }},\n  \
             \"privacy\": {{ \"version\": \"2\", \"sha256\": \"{privacy}\" }},\n  \"disclosure_version\": \"2\"\n}}\n"
        )
    }

    #[test]
    fn finds_both_hashes_in_order() {
        assert_eq!(manifest_hashes(&manifest(A, B)), vec![A.to_string(), B.to_string()]);
    }

    #[test]
    fn tolerates_tight_json() {
        let tight = format!("{{\"terms\":{{\"sha256\":\"{A}\"}},\"privacy\":{{\"sha256\":\"{B}\"}}}}");
        assert_eq!(manifest_hashes(&tight), vec![A.to_string(), B.to_string()]);
    }

    #[test]
    fn ignores_a_value_that_is_not_a_hash() {
        let odd = "{\"sha256\": \"not-a-hash\", \"sha256\": \"\"}";
        assert!(manifest_hashes(odd).is_empty());
    }

    #[test]
    fn a_bundle_carrying_both_hashes_agrees() {
        let js = format!("var tl={{terms:{{version:\"2\",sha256:\"{A}\"}},privacy:{{sha256:\"{B}\"}}}};");
        assert_eq!(dist_verdict(Some(&manifest(A, B)), Some(&js)), DistVerdict::Agrees);
    }

    #[test]
    fn a_stale_bundle_names_what_it_lacks() {
        // The bundle still carries v1's privacy hash and nothing of v2.
        let js = "sha256:\"a26e3c79cea31e56a098ea88b910364939b583046e02686741145861eb0ec8be\"";
        match dist_verdict(Some(&manifest(A, B)), Some(js)) {
            DistVerdict::Disagrees { missing } => {
                assert_eq!(missing, vec![A.to_string(), B.to_string()]);
            }
            other => panic!("expected Disagrees, got {other:?}"),
        }
    }

    #[test]
    fn one_stale_half_is_still_a_disagreement() {
        let js = format!("sha256:\"{A}\"");
        assert_eq!(
            dist_verdict(Some(&manifest(A, B)), Some(&js)),
            DistVerdict::Disagrees { missing: vec![B.to_string()] }
        );
    }

    #[test]
    fn no_manifest_is_not_this_gates_problem() {
        assert_eq!(dist_verdict(None, Some("anything")), DistVerdict::NoLegal);
        assert_eq!(dist_verdict(Some("  \n"), Some("anything")), DistVerdict::NoLegal);
        // Even with no dist either: the manifest question is answered first.
        assert_eq!(dist_verdict(None, None), DistVerdict::NoLegal);
    }

    #[test]
    fn no_dist_is_a_warning_case() {
        assert_eq!(dist_verdict(Some(&manifest(A, B)), None), DistVerdict::NoDist);
    }

    #[test]
    fn refusal_names_the_hashes_and_the_fix() {
        let text = dist_refusal(&[A.to_string()]);
        assert!(text.contains(A));
        assert!(text.contains("pnpm --dir vori-web build"));
        assert!(text.contains("not the one this build ships"));
    }
}
