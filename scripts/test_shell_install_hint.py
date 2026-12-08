"""T3.2 — the tmux install hint follows the distro, read from os-release. Pure:
fixture files, no tmux.

    python scripts/test_shell_install_hint.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.shell import tmux  # noqa: E402

FAILS: list[str] = []
N = [0]


def check(name: str, got, want) -> None:
    N[0] += 1
    if got == want:
        print(f"  ok  {name}")
    else:
        FAILS.append(name)
        print(f"FAIL  {name}\n        got  {got!r}\n        want {want!r}")


_dir = tempfile.mkdtemp()


def fixture(name: str, body: str) -> str:
    path = os.path.join(_dir, name)
    with open(path, "w") as f:
        f.write(body)
    return path


def hint(path: str, platform: str = "linux") -> str:
    return tmux.install_command(platform, path)


print("\n  install hint by distro\n")
CASES = {
    "ubuntu": ('NAME="Ubuntu"\nID=ubuntu\nID_LIKE=debian\n', "apt"),
    "debian": ("ID=debian\n", "apt"),
    "mint": ('ID=linuxmint\nID_LIKE="ubuntu debian"\n', "apt"),
    "fedora": ("ID=fedora\n", "dnf"),
    "rocky": ('ID="rocky"\nID_LIKE="rhel centos fedora"\n', "dnf"),
    "arch": ("ID=arch\n", "pacman"),
    "manjaro": ("ID=manjaro\nID_LIKE=arch\n", "pacman"),
    "tumbleweed": ('ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"\n', "zypper"),
    "alpine": ("ID=alpine\n", "apk"),
}
for name, (body, tool) in CASES.items():
    cmd = hint(fixture(name, body))
    check(f"{name} -> {tool}", tool in cmd and cmd.endswith("tmux"), True)

# the refusal side: nothing we know of is a generic hint, never a guess
for name, body in {
    "unknown distro": 'ID=somethingnew\nID_LIKE="another thing"\n',
    "empty file": "",
    "garbage": "not a key value file\n\x00\x01",
}.items():
    check(f"{name} names no package manager", hint(fixture(name, body)), "")
check("missing os-release names none", hint(os.path.join(_dir, "absent")), "")

# a hint is only an apt line when the distro really is apt
debian = fixture("deb2", "ID=ubuntu\n")
check("quoted ID parses", hint(fixture("q", 'ID="fedora"\n')), "sudo dnf install tmux")
check("ID wins over a later ID_LIKE", hint(fixture("w", "ID=fedora\nID_LIKE=debian\n")),
      "sudo dnf install tmux")

# Windows never gets apt — even when an apt os-release is lying around
for plat in ("win32", "cygwin"):
    check(f"{plat} with an apt os-release gives nothing", tmux.install_command(plat, debian), "")
check("macOS ignores os-release", tmux.install_command("darwin", debian), "brew install tmux")

# the sentences the panel shows
real = sys.platform
try:
    sys.platform = "win32"
    msg = tmux._missing_sentence()
    check("windows sentence has no apt", "apt" in msg, False)
    check("windows hint is empty", tmux._install_hint(), "")
    sys.platform = "linux"
    tmux.OS_RELEASE_PATH = fixture("unk", "ID=somethingnew\n")
    check("unknown linux sentence is generic",
          tmux._missing_sentence(), "tmux not found — install it with your package manager")
finally:
    sys.platform = real

print(f"\n  {N[0] - len(FAILS)}/{N[0]} passed\n")
sys.exit(1 if FAILS else 0)
