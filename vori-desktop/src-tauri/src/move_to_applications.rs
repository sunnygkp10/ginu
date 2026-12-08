//! A copy of vori launched from a mounted DMG, Gatekeeper's translocation
//! sandbox (`/private/var/.../AppTranslocation/...`), or a stray Downloads
//! folder is either read-only or thrown away on the next reboot — the
//! updater (`updates.rs`) rewrites the `.app` bundle in place, and neither
//! location survives that. `run()` in lib.rs checks this once at startup and,
//! if the running copy isn't installed, offers to move it to `/Applications`
//! (or `~/Applications` when `/Applications` isn't writable) and relaunch
//! from there before anything else (audio, session) starts.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

/// Walk up from the running executable to the `.app` bundle that contains it
/// (`Ginu.app/Contents/MacOS/vori` -> `Ginu.app`). Pure path arithmetic, so a
/// made-up path exercises it exactly like a real `std::env::current_exe()`
/// does — and a bare `cargo run` binary, which has no `.app` ancestor,
/// correctly resolves to `None` rather than false-positiving on a move.
pub fn bundle_dir(exe: &Path) -> Option<PathBuf> {
    exe.ancestors()
        .find(|p| p.extension().is_some_and(|e| e == "app"))
        .map(Path::to_path_buf)
}

/// Whether `bundle` needs moving before it can be trusted with updates.
/// `/Applications` and `home/Applications` are both real, writable, permanent
/// installs; anywhere else — the DMG's own `/Volumes/...` mount, a
/// translocation sandbox, Downloads, Desktop — is not.
pub fn needs_move(bundle: &Path, home: &Path) -> bool {
    match bundle.parent() {
        Some(parent) => parent != Path::new("/Applications") && parent != home.join("Applications"),
        None => false,
    }
}

/// Why a move did not happen. `WouldDowngrade` is distinct from every other
/// failure because it isn't a failure at all from the installed copy's point
/// of view — it's `move_and_relaunch` correctly declining to overwrite
/// something newer with something older, and the caller (lib.rs) shows a
/// different dialog for it rather than folding it into "couldn't move".
#[derive(Debug, PartialEq, Eq)]
pub enum MoveError {
    /// `installed` (already at the destination) is a newer
    /// `CFBundleShortVersionString` than `running` (the copy that was about
    /// to be moved there). Nothing was touched.
    WouldDowngrade { installed: String, running: String },
    Other(String),
}

impl std::fmt::Display for MoveError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            MoveError::WouldDowngrade { installed, running } => write!(
                f,
                "the installed copy ({installed}) is newer than this one ({running}); nothing was moved"
            ),
            MoveError::Other(msg) => write!(f, "{msg}"),
        }
    }
}

impl std::error::Error for MoveError {}

/// Copy `bundle` into `/Applications` (or `~/Applications`, see
/// `destination_root`) and launch the new copy. The original is left exactly
/// where it was — deleting a DMG's contents isn't possible anyway, and
/// deleting a Downloads copy is the user's call, not the app's. Does not
/// exit this process: the caller has a running session to stop first
/// (`stop_session_for_exit` in lib.rs), the same as any other quit path.
pub fn move_and_relaunch(bundle: &Path) -> Result<(), MoveError> {
    let home = std::env::var_os("HOME")
        .map(PathBuf::from)
        .ok_or_else(|| MoveError::Other("no $HOME in the environment".to_string()))?;
    let primary = Path::new("/Applications");
    let root = destination_root(primary, &home);
    if root != primary {
        fs::create_dir_all(&root)
            .map_err(|e| MoveError::Other(format!("couldn't create {}: {e}", root.display())))?;
    }

    let dest = move_bundle(bundle, &root)?;

    Command::new("open")
        .arg(&dest)
        .spawn()
        .map_err(|e| MoveError::Other(format!("couldn't relaunch from {}: {e}", dest.display())))?;

    Ok(())
}

/// `/Applications` is writable only by members of the admin group; a
/// standard account (or a managed machine that has locked it down further)
/// can't write there at all, and a move that failed silently there would
/// look like nothing happened. `~/Applications` is the per-user equivalent
/// macOS itself recognises — Finder, Spotlight and LaunchServices all look
/// there — so it's the fallback rather than a hard failure.
///
/// Takes `primary` as an argument (rather than hard-coding `/Applications`)
/// so a test can stand in a temp directory for it; production always passes
/// the real path.
pub fn destination_root(primary: &Path, home: &Path) -> PathBuf {
    if is_writable_dir(primary) {
        primary.to_path_buf()
    } else {
        home.join("Applications")
    }
}

/// Whether `dir` can actually be written to right now — checked by trying,
/// not by reading permission bits, since admin-group membership and ACLs
/// don't show up in `Metadata::permissions()`.
fn is_writable_dir(dir: &Path) -> bool {
    let probe = dir.join(format!(".vori-write-test-{}", std::process::id()));
    match fs::File::create(&probe) {
        Ok(_) => {
            let _ = fs::remove_file(&probe);
            true
        }
        Err(_) => false,
    }
}

/// The temp sibling a copy lands in before it's swapped into place, and the
/// name the previous install is parked under mid-swap. Both live inside
/// `dest_root` itself — never a system temp dir — so the swap below is a
/// same-filesystem rename, not a cross-device copy.
fn incoming_path(dest_root: &Path, name: &std::ffi::OsStr) -> PathBuf {
    dest_root.join(format!(".{}.incoming", name.to_string_lossy()))
}
fn previous_path(dest_root: &Path, name: &std::ffi::OsStr) -> PathBuf {
    dest_root.join(format!(".{}.previous", name.to_string_lossy()))
}

/// Copies `bundle` into `dest_root`, swapping it in only once the copy has
/// fully succeeded. The existing install (if any) is never removed before
/// the new one is known-good: the copy lands in a temp sibling first, the
/// existing install is renamed aside, the temp copy is renamed into its
/// place, and only then is the old one deleted. Any failure along the way —
/// a partial copy, a rename that can't complete — removes the partial temp
/// copy, puts a renamed-aside original straight back, and leaves the
/// existing install exactly as it was; the user is never left with no app
/// at all.
///
/// Also refuses outright, before touching anything, if `dest_root` already
/// holds a newer version than `bundle` — see `MoveError::WouldDowngrade`.
fn move_bundle(bundle: &Path, dest_root: &Path) -> Result<PathBuf, MoveError> {
    let name = bundle
        .file_name()
        .ok_or_else(|| MoveError::Other(format!("{} has no file name", bundle.display())))?;
    let dest = dest_root.join(name);

    if dest.exists() {
        if let (Some(installed), Some(running)) = (bundle_version(&dest), bundle_version(bundle)) {
            if version_is_newer(&installed, &running) {
                return Err(MoveError::WouldDowngrade { installed, running });
            }
        }
    }

    let incoming = incoming_path(dest_root, name);
    // A stale leftover from a previous failed attempt must not block this
    // one; ignored because `incoming` may equally well not exist yet.
    let _ = fs::remove_dir_all(&incoming);

    if let Err(e) = copy_dir_recursive(bundle, &incoming) {
        let _ = fs::remove_dir_all(&incoming);
        return Err(MoveError::Other(e));
    }

    if dest.exists() {
        let previous = previous_path(dest_root, name);
        let _ = fs::remove_dir_all(&previous);
        if let Err(e) = fs::rename(&dest, &previous) {
            let _ = fs::remove_dir_all(&incoming);
            return Err(MoveError::Other(format!(
                "couldn't move the existing {} aside: {e}",
                dest.display()
            )));
        }
        if let Err(e) = fs::rename(&incoming, &dest) {
            // The new copy didn't land — put the original straight back
            // rather than leaving the destination empty.
            let _ = fs::rename(&previous, &dest);
            let _ = fs::remove_dir_all(&incoming);
            return Err(MoveError::Other(format!(
                "couldn't install the new copy at {}: {e}",
                dest.display()
            )));
        }
        let _ = fs::remove_dir_all(&previous);
    } else if let Err(e) = fs::rename(&incoming, &dest) {
        let _ = fs::remove_dir_all(&incoming);
        return Err(MoveError::Other(format!(
            "couldn't install the new copy at {}: {e}",
            dest.display()
        )));
    }

    Ok(dest)
}

/// `CFBundleShortVersionString` out of `bundle/Contents/Info.plist`, or
/// `None` on anything unreadable/unparsable — an unreadable version never
/// blocks a move, it only means the downgrade check has nothing to compare.
fn bundle_version(bundle: &Path) -> Option<String> {
    let value = plist::Value::from_file(bundle.join("Contents/Info.plist")).ok()?;
    value
        .as_dictionary()?
        .get("CFBundleShortVersionString")?
        .as_string()
        .map(str::to_string)
}

/// Dotted numeric version compare (`"0.10.0" > "0.9.0"`, unlike a plain
/// string compare). Anything that doesn't parse as all-numeric dotted
/// components is never treated as newer — a garbled or non-numeric version
/// string must not block a move that would otherwise be allowed.
fn version_is_newer(a: &str, b: &str) -> bool {
    fn parts(v: &str) -> Option<Vec<u64>> {
        v.split('.').map(|p| p.parse::<u64>().ok()).collect()
    }
    match (parts(a), parts(b)) {
        (Some(pa), Some(pb)) => {
            let len = pa.len().max(pb.len());
            for i in 0..len {
                let x = pa.get(i).copied().unwrap_or(0);
                let y = pb.get(i).copied().unwrap_or(0);
                if x != y {
                    return x > y;
                }
            }
            false
        }
        _ => false,
    }
}

fn copy_dir_recursive(src: &Path, dst: &Path) -> Result<(), String> {
    fs::create_dir_all(dst).map_err(|e| format!("couldn't create {}: {e}", dst.display()))?;
    for entry in fs::read_dir(src).map_err(|e| format!("couldn't read {}: {e}", src.display()))? {
        let entry = entry.map_err(|e| e.to_string())?;
        let file_type = entry.file_type().map_err(|e| e.to_string())?;
        let dst_path = dst.join(entry.file_name());
        if file_type.is_symlink() {
            let target = fs::read_link(entry.path()).map_err(|e| e.to_string())?;
            std::os::unix::fs::symlink(target, &dst_path)
                .map_err(|e| format!("couldn't link {}: {e}", dst_path.display()))?;
        } else if file_type.is_dir() {
            copy_dir_recursive(&entry.path(), &dst_path)?;
        } else {
            fs::copy(entry.path(), &dst_path)
                .map_err(|e| format!("couldn't copy {}: {e}", dst_path.display()))?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    fn unique_tmp(tag: &str) -> PathBuf {
        std::env::temp_dir().join(format!(
            "vori-move-test-{tag}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ))
    }

    fn write_bundle(bundle: &Path, version: &str) {
        fs::create_dir_all(bundle.join("Contents")).unwrap();
        let xml = format!(
            r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleShortVersionString</key>
    <string>{version}</string>
</dict>
</plist>
"#
        );
        fs::write(bundle.join("Contents/Info.plist"), xml).unwrap();
    }

    #[test]
    fn bundle_dir_finds_the_app_ancestor_of_the_running_binary() {
        let exe = Path::new("/Applications/Ginu.app/Contents/MacOS/ginu-desktop");
        assert_eq!(bundle_dir(exe), Some(PathBuf::from("/Applications/Ginu.app")));
    }

    #[test]
    fn bundle_dir_is_none_outside_any_app_bundle() {
        let exe = Path::new("/Users/alex/code/ginu-desktop/target/debug/ginu-desktop");
        assert_eq!(bundle_dir(exe), None);
    }

    #[test]
    fn installed_in_applications_does_not_need_a_move() {
        let bundle = Path::new("/Applications/Ginu.app");
        let home = Path::new("/Users/alex");
        assert!(!needs_move(bundle, home));
    }

    #[test]
    fn installed_in_the_users_own_applications_does_not_need_a_move() {
        let bundle = Path::new("/Users/alex/Applications/Ginu.app");
        let home = Path::new("/Users/alex");
        assert!(!needs_move(bundle, home));
    }

    #[test]
    fn launched_from_a_mounted_dmg_needs_a_move() {
        let bundle = Path::new("/Volumes/Ginu 0.2.1/Ginu.app");
        let home = Path::new("/Users/alex");
        assert!(needs_move(bundle, home));
    }

    #[test]
    fn launched_translocated_needs_a_move() {
        let bundle = Path::new(
            "/private/var/folders/zz/T/AppTranslocation/3B2C1A/d/Ginu.app",
        );
        let home = Path::new("/Users/alex");
        assert!(needs_move(bundle, home));
    }

    #[test]
    fn launched_from_downloads_needs_a_move() {
        let bundle = Path::new("/Users/alex/Downloads/Ginu.app");
        let home = Path::new("/Users/alex");
        assert!(needs_move(bundle, home));
    }

    #[test]
    fn copy_dir_recursive_preserves_bundle_contents_and_symlinks() {
        let tmp = unique_tmp("copy");
        let src_bundle = tmp.join("source/Ginu.app");
        let contents = src_bundle.join("Contents/MacOS");
        fs::create_dir_all(&contents).unwrap();
        fs::write(contents.join("ginu-desktop"), b"binary").unwrap();
        std::os::unix::fs::symlink("ginu-desktop", contents.join("ginu-link")).unwrap();

        // move_and_relaunch itself always targets the real /Applications (or
        // spawns `open`), so it's not something a test can call —
        // copy_dir_recursive is the part of the move this test can prove
        // directly.
        let dest = tmp.join("dest/Ginu.app");
        copy_dir_recursive(&src_bundle, &dest).unwrap();

        assert_eq!(
            fs::read(dest.join("Contents/MacOS/ginu-desktop")).unwrap(),
            b"binary"
        );
        assert_eq!(
            fs::read_link(dest.join("Contents/MacOS/ginu-link")).unwrap(),
            Path::new("ginu-desktop")
        );

        fs::remove_dir_all(&tmp).ok();
    }

    #[test]
    fn failed_copy_leaves_existing_destination_intact() {
        let tmp = unique_tmp("failed-copy");
        let dest_root = tmp.join("dest_root");
        fs::create_dir_all(&dest_root).unwrap();

        let dest_bundle = dest_root.join("Ginu.app");
        write_bundle(&dest_bundle, "1.0.0");
        fs::write(dest_bundle.join("Contents/marker"), b"original").unwrap();

        let src_bundle = tmp.join("source/Ginu.app");
        write_bundle(&src_bundle, "1.0.0");

        // A plain file sitting exactly where move_bundle wants to create its
        // incoming temp directory makes the copy fail before anything about
        // the existing install is touched — deterministic, unlike relying on
        // permission bits which root/CI can bypass.
        fs::write(incoming_path(&dest_root, std::ffi::OsStr::new("Ginu.app")), b"blocker").unwrap();

        let result = move_bundle(&src_bundle, &dest_root);

        assert!(result.is_err());
        assert_eq!(
            fs::read(dest_bundle.join("Contents/marker")).unwrap(),
            b"original"
        );

        fs::remove_dir_all(&tmp).ok();
    }

    #[test]
    fn newer_installed_version_refuses_the_move() {
        let tmp = unique_tmp("downgrade");
        let dest_root = tmp.join("dest_root");
        fs::create_dir_all(&dest_root).unwrap();

        let dest_bundle = dest_root.join("Ginu.app");
        write_bundle(&dest_bundle, "2.0.0");
        fs::write(dest_bundle.join("Contents/marker"), b"newer-install").unwrap();

        let src_bundle = tmp.join("source/Ginu.app");
        write_bundle(&src_bundle, "1.5.0");

        let result = move_bundle(&src_bundle, &dest_root);

        assert_eq!(
            result,
            Err(MoveError::WouldDowngrade {
                installed: "2.0.0".to_string(),
                running: "1.5.0".to_string(),
            })
        );
        // Refused before anything was touched: the existing install's own
        // file is still exactly what it was.
        assert_eq!(
            fs::read(dest_bundle.join("Contents/marker")).unwrap(),
            b"newer-install"
        );

        fs::remove_dir_all(&tmp).ok();
    }

    #[test]
    fn same_or_older_installed_version_allows_the_move() {
        let tmp = unique_tmp("upgrade");
        let dest_root = tmp.join("dest_root");
        fs::create_dir_all(&dest_root).unwrap();

        let dest_bundle = dest_root.join("Ginu.app");
        write_bundle(&dest_bundle, "1.0.0");

        let src_bundle = tmp.join("source/Ginu.app");
        write_bundle(&src_bundle, "1.5.0");

        let dest = move_bundle(&src_bundle, &dest_root).unwrap();
        assert_eq!(
            plist::Value::from_file(dest.join("Contents/Info.plist"))
                .unwrap()
                .as_dictionary()
                .unwrap()
                .get("CFBundleShortVersionString")
                .unwrap()
                .as_string()
                .unwrap(),
            "1.5.0"
        );

        fs::remove_dir_all(&tmp).ok();
    }

    #[test]
    fn unwritable_primary_root_falls_back_to_home_applications() {
        let tmp = unique_tmp("unwritable-root");
        let primary = tmp.join("Applications");
        fs::create_dir_all(&primary).unwrap();
        let mut perms = fs::metadata(&primary).unwrap().permissions();
        perms.set_mode(0o500); // read + execute, no write
        fs::set_permissions(&primary, perms).unwrap();

        let home = tmp.join("home");
        fs::create_dir_all(&home).unwrap();

        let root = destination_root(&primary, &home);
        assert_eq!(root, home.join("Applications"));

        // restore so the temp dir can actually be removed
        let mut perms = fs::metadata(&primary).unwrap().permissions();
        perms.set_mode(0o700);
        fs::set_permissions(&primary, perms).unwrap();
        fs::remove_dir_all(&tmp).ok();
    }

    #[test]
    fn writable_primary_root_is_used_as_is() {
        let tmp = unique_tmp("writable-root");
        let primary = tmp.join("Applications");
        fs::create_dir_all(&primary).unwrap();
        let home = tmp.join("home");
        fs::create_dir_all(&home).unwrap();

        assert_eq!(destination_root(&primary, &home), primary);

        fs::remove_dir_all(&tmp).ok();
    }
}
