"""The `winreg` half of `vori.onboarding.pathprobe`'s PATH rebuild (§1.2).

Reading and writing the two `Path` values Windows itself merges into a
fresh process's environment (`HKEY_LOCAL_MACHINE`'s system-wide one,
`HKEY_CURRENT_USER`'s per-user one) is an OS-specific API by design.md
§1's question 2, so it lives here rather than in `vori/onboarding/`. Same
discipline as every other module in this package: `winreg` is imported
inside the function body, never at module scope, so importing this module
on macOS/Linux (a test faking the reader/writer) never touches a library
that does not exist there.
"""
from __future__ import annotations


def default_registry_reader(hive_name: str, subkey: str) -> str:
    """`(hive_name, subkey) -> the key's "Path" value, or "" when absent.`

    `hive_name` is a `winreg` constant's attribute name
    ("HKEY_LOCAL_MACHINE", "HKEY_CURRENT_USER") rather than the constant
    itself, so callers stay importable — and fakeable in a test — on a
    machine with no `winreg` at all.
    """
    import winreg
    hive = getattr(winreg, hive_name)
    try:
        with winreg.OpenKey(hive, subkey) as key:
            value, _kind = winreg.QueryValueEx(key, "Path")
            return value or ""
    except OSError:
        return ""


def default_registry_writer(hive_name: str, subkey: str, value: str) -> None:
    """Writes the raw (unexpanded) string as `REG_EXPAND_SZ`."""
    import winreg
    hive = getattr(winreg, hive_name)
    with winreg.CreateKeyEx(hive, subkey, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "Path", 0, winreg.REG_EXPAND_SZ, value)


def broadcast_environment_change() -> None:
    """Tell every top-level window that the environment changed, so a
    *new* shell opened from the Start Menu picks up the HKCU `Path` write
    without a logoff.

    A raw registry write is not enough on its own: Explorer.exe caches its
    own environment block at logon, and every shell it spawns inherits
    that cached copy, not a fresh registry read — the same reason a plain
    terminal opened right after an installer runs still reports the old
    PATH. The Environment Variables dialog (and installers that bother)
    fix this by broadcasting `WM_SETTINGCHANGE` with `"Environment"` as
    the change being announced; Explorer listens for exactly that and
    refreshes its cached block, so windows it spawns afterwards see the
    new value. `SendMessageTimeout` rather than `SendMessage`: broadcasts
    go to every top-level window, including ones that are hung, and a
    plain `SendMessage` blocks on each of those in turn.

    Best-effort and silent on failure — a registry write that already
    succeeded must never be reported as a failure because the follow-up
    notification didn't land; the value is correct either way; only *when*
    other windows notice moves.
    """
    import ctypes

    HWND_BROADCAST = 0xFFFF
    WM_SETTINGCHANGE = 0x001A
    SMTO_ABORTIFHUNG = 0x0002
    try:
        result = ctypes.c_long()
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment",
            SMTO_ABORTIFHUNG, 5000, ctypes.byref(result))
    except Exception:
        pass
