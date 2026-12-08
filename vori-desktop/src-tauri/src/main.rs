// Prevents an extra console window on Windows in release builds. This is
// also exactly why the shell's own diagnostics — everything `shell_log`
// (lib.rs) and `fatal_setup_failure`'s native message box write — can't
// rely on stderr reaching anywhere on Windows: there is no console to write
// it to (§1 #10, G12).
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    vori_desktop_lib::run()
}
