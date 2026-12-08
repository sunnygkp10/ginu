"""The platform seam: every OS-specific thing vori does, behind an interface.

FR-11's eight services and nothing else. The rule that decides whether a
line of code belongs under here is design §1's second and third questions:
does it call an OS-specific API or binary (`ctypes` against a system
framework, `fcntl`, `termios`, `pty`, `msvcrt`, `winreg`, `plistlib`,
`caffeinate`, `launchctl`, `systemd-inhibit`, `tmux`), or does it name an
audio API or an audio device. Either answer puts it in `<os>/`.

    services.py   the interfaces, and what each one promises
    select.py     target → implementation, overridable, refusing
    audio.py      the AudioDevice Protocol (T2.5, §2.11.1)
    darwin/ windows/ linux/    one module per service per target

`services.py` and `select.py` import nothing OS-specific and nothing that
is not in the standard library: they must both stay importable on a machine
where every one of these implementations would fail.

This package is named `platform` and the standard library's `platform`
module is the one every file here still gets from `import platform` —
absolute imports have been the default since Python 3, so the shadowing
this name looks like it causes does not happen.
"""
