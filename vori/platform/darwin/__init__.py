"""macOS's implementation of the eight OS services (§4.1, T2.2).

One module per service, each satisfying `services.Implementation`: a
module-level `id` and `service` that must match the row
`platform/select.CANDIDATES` files it under, an `available()` that answers
whether *this machine* can run it, and a `build()` that constructs the
object without starting anything.

    keepawake.py   caffeinate -dims -w <pid>
    autostart.py   a launchd user agent, plist and all
    devices.py     the CoreAudio default-device poller
    secrets.py     keyring, and whichever backend it found
    lock.py        fcntl.flock, non-blocking, held for the process lifetime
    terminal.py    the pty pair the built-in shell forks onto
    mic.py         TCC, asked of the audio helper            (T2.4)
    audio.py       the VoiceProcessingIO duplex unit         (T2.6)

These modules are the allow-listed side of the seam: `ctypes`, `fcntl`,
`plistlib`, `pty`, `termios` and `keyring` belong here and nowhere above.
`scripts/check_seam_imports.py` permits everything under `vori/platform/`
for exactly that reason, which is also why nothing here may creep back the
other way — an above-seam module that imports one of these by name has
moved the seam rather than crossed it, and the checker cannot see that.

Nothing imports a module in this package directly. `platform/select.py`
imports the one it chose, at the moment it chooses it, so a Linux box
never loads CoreAudio and a test can point the selector somewhere else.
"""
