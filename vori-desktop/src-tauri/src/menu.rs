//! The application menu (onboarding design §11.1, ON-35 … ON-42).
//!
//! A Help submenu follows Edit (in-app help design §4): Take the Tour, User
//! Guide, Keyboard Shortcuts, Report a Bug…, What's New. Each item shows the window and emits
//! `vori://open-help` with a target; the page owns the routes. No
//! accelerators (decision 4). On macOS it is registered as the app's Help
//! menu, so the OS adds its search field.
//!
//! Five items: About, Settings…, Check for Update…, Restart session, Quit. On
//! macOS they are the application menu — the first submenu, which the OS puts
//! under the app's name. On Windows and Linux Tauri places the same menu in
//! the window, which is ON-35's in-window menu for free, with Ctrl in place of
//! ⌘.
//!
//! Every item has an accelerator or is reachable by the menu bar's own
//! keyboard navigation (ON-42), and every item that touches the session routes
//! through the same supervisor functions the tray uses. There is exactly one
//! implementation of "restart" and one of "quit" in this crate; two would
//! eventually disagree, and the way they would disagree is a session left
//! running with the microphone open after the app is gone.

use tauri::menu::{Menu, MenuEvent, MenuItem, PredefinedMenuItem, Submenu};
use tauri::{AppHandle, Manager, Runtime};

pub const ABOUT: &str = "menu-about";
pub const SETTINGS: &str = "menu-settings";
pub const CHECK_UPDATE: &str = "menu-check-update";
pub const RESTART: &str = "menu-restart-session";
pub const QUIT: &str = "menu-quit";
pub const HELP_TOUR: &str = "menu-help-tour";
pub const HELP: &str = "menu-help";
pub const HELP_SHORTCUTS: &str = "menu-help-shortcuts";
pub const HELP_BUG: &str = "menu-help-bug";
pub const HELP_WHATS_NEW: &str = "menu-help-whats-new";

/// The Help items, in menu order: id, label, and the target the page routes
/// (`vori-web/src/app/desktop.ts` `HELP_TARGETS`). Labels carry no product
/// name, so a rename never touches this table.
pub const HELP_ITEMS: [(&str, &str, &str); 5] = [
    (HELP_TOUR, "Take the Tour", "tour"),
    (HELP, "User Guide", "index"),
    (HELP_SHORTCUTS, "Keyboard Shortcuts", "shortcuts"),
    (HELP_BUG, "Report a Bug…", "bug"),
    (HELP_WHATS_NEW, "What's New", "whats-new"),
];

/// The page-side target for a Help menu id, or None if it is not one.
pub fn help_target(id: &str) -> Option<&'static str> {
    HELP_ITEMS.iter().find(|(item, _, _)| *item == id).map(|(_, _, target)| *target)
}

/// Build the menu and hand it back for `app.set_menu`.
///
/// About is a *custom* item rather than `PredefinedMenuItem::about`, which is
/// the one place this departs from §11.1's table. `AboutMetadata` is fixed
/// when the menu is built — at setup, before any session exists — and §11.3
/// (task 6.4) requires the dialog to show the session's version alongside the
/// shell's when they differ. A native About panel cannot do that, so the item
/// opens a message dialog that can.
pub fn build<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<Menu<R>> {
    let about = MenuItem::with_id(app, ABOUT, "About Ginu", true, None::<&str>)?;
    let settings = MenuItem::with_id(app, SETTINGS, "Settings…", true, Some("CmdOrCtrl+,"))?;
    let check = MenuItem::with_id(
        app,
        CHECK_UPDATE,
        "Check for Update…",
        true,
        None::<&str>,
    )?;
    let restart = MenuItem::with_id(
        app,
        RESTART,
        "Restart session",
        true,
        Some("CmdOrCtrl+Shift+R"),
    )?;
    // Not `PredefinedMenuItem::quit`. The predefined item ends the process by
    // the platform's own route, and what has to happen first here is stopping
    // a child process and releasing a microphone (§3.3, ON-37). A custom item
    // that calls `quit()` is the only way to be sure the ordering holds, and
    // it is also the only form available on Linux, where the predefined quit
    // is unsupported (R §6.4).
    let quit = MenuItem::with_id(app, QUIT, "Quit Ginu", true, Some("CmdOrCtrl+Q"))?;

    let sep_a = PredefinedMenuItem::separator(app)?;
    let sep_b = PredefinedMenuItem::separator(app)?;

    let app_menu = Submenu::with_items(
        app,
        "Ginu",
        true,
        &[&about, &sep_a, &settings, &check, &restart, &sep_b, &quit],
    )?;

    // On macOS the first submenu *is* the application menu; the standard
    // Edit submenu is what makes ⌘C/⌘V/⌘A work in the composer, and Tauri's
    // default menu carries it. Losing it to a custom menu would break typing
    // in a voice app's text box, which is not a trade worth making for a
    // tidier menu bar.
    let edit = Submenu::with_items(
        app,
        "Edit",
        true,
        &[
            &PredefinedMenuItem::undo(app, None)?,
            &PredefinedMenuItem::redo(app, None)?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::cut(app, None)?,
            &PredefinedMenuItem::copy(app, None)?,
            &PredefinedMenuItem::paste(app, None)?,
            &PredefinedMenuItem::select_all(app, None)?,
        ],
    )?;

    let help_items = HELP_ITEMS
        .iter()
        .map(|(id, label, _)| MenuItem::with_id(app, *id, *label, true, None::<&str>))
        .collect::<tauri::Result<Vec<_>>>()?;
    let help_refs: Vec<&dyn tauri::menu::IsMenuItem<R>> =
        help_items.iter().map(|item| item as &dyn tauri::menu::IsMenuItem<R>).collect();
    let help = Submenu::with_items(app, "Help", true, &help_refs)?;
    // Best effort: without it macOS still finds a menu titled "Help" by name;
    // only the OS search field depends on the explicit registration.
    #[cfg(target_os = "macos")]
    let _ = help.set_as_help_menu_for_nsapp();

    Menu::with_items(app, &[&app_menu, &edit, &help])
}

/// What the menu and the tray both call. `on_menu` is the shell's single
/// answer to "the user chose something native"; `lib.rs` gives it the two
/// session actions it cannot implement here without dragging the supervisor
/// into this module's signature.
pub fn dispatch<R: Runtime>(
    app: &AppHandle<R>,
    event: &MenuEvent,
    about: impl FnOnce(&AppHandle<R>),
    check_update: impl FnOnce(&AppHandle<R>),
    restart: impl FnOnce(&AppHandle<R>),
    quit: impl FnOnce(&AppHandle<R>),
) {
    match event.id.as_ref() {
        ABOUT => about(app),
        CHECK_UPDATE => check_update(app),
        RESTART => restart(app),
        QUIT => quit(app),
        SETTINGS => open_settings(app),
        id => {
            if let Some(target) = help_target(id) {
                open_help(app, target)
            }
        }
    }
}

/// Settings… — show the window first if it was hidden (closing `main` hides
/// it, so the menu item has to be able to bring it back), then ask the page to
/// navigate. The shell does not know the route; the page does.
pub fn open_settings<R: Runtime>(app: &AppHandle<R>) {
    use tauri::Emitter;
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.set_focus();
    }
    let _ = app.emit("vori://open-settings", ());
}

/// A Help menu item — the same shape as Settings…: bring the window back,
/// then tell the page which help target was chosen.
pub fn open_help<R: Runtime>(app: &AppHandle<R>, target: &str) {
    use tauri::Emitter;
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.set_focus();
    }
    let _ = app.emit("vori://open-help", target);
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    #[test]
    fn help_ids_are_unique_and_disjoint_from_the_app_menu() {
        let ids: Vec<&str> = HELP_ITEMS.iter().map(|(id, _, _)| *id).collect();
        let set: HashSet<&str> = ids.iter().copied().collect();
        assert_eq!(set.len(), ids.len());
        for other in [ABOUT, SETTINGS, CHECK_UPDATE, RESTART, QUIT] {
            assert!(!set.contains(other), "{other} is also a help id");
        }
    }

    #[test]
    fn every_help_id_has_the_target_the_page_routes() {
        assert_eq!(help_target(HELP_TOUR), Some("tour"));
        assert_eq!(help_target(HELP), Some("index"));
        assert_eq!(help_target(HELP_SHORTCUTS), Some("shortcuts"));
        assert_eq!(help_target(HELP_BUG), Some("bug"));
        assert_eq!(help_target(HELP_WHATS_NEW), Some("whats-new"));
        assert_eq!(help_target(SETTINGS), None);
        assert_eq!(help_target("menu-help-nope"), None);
    }

    #[test]
    fn help_labels_carry_no_product_name() {
        for (_, label, _) in HELP_ITEMS {
            assert!(!label.to_lowercase().contains("ginu"), "{label}");
        }
    }
}

