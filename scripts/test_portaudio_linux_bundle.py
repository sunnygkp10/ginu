#!/usr/bin/env python3
"""The Linux tree's own PortAudio: bundling, and the loader that finds it.

A clean Ubuntu desktop has no libportaudio2, so `import sounddevice` raises
OSError and the app has neither ears nor voice. Pinned here:

1. `import_sounddevice()` answers sounddevice's `find_library("portaudio")`
   with the tree's `lib/libportaudio.so.2` when it exists, and puts the real
   `find_library` back afterwards.
2. `bundle_linux_portaudio` copies the build's library into the tree and
   refuses (rather than skips) when the build supplied none.

Run:  python scripts/test_portaudio_linux_bundle.py
"""
from __future__ import annotations

import ctypes.util
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import runtime_tree as rt  # noqa: E402
from vori.platform import _sounddevice as sdmod  # noqa: E402

FAILS = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        FAILS.append(name)


def test_loader():
    with tempfile.TemporaryDirectory() as d:
        lib = Path(d) / "lib" / "libportaudio.so.2"
        lib.parent.mkdir()
        lib.write_bytes(b"x")
        real_platform, real_prefix = sys.platform, sys.prefix
        seen = {}
        # A stand-in that asks the question sounddevice asks at import.
        sys.modules.pop("sounddevice", None)
        import importlib.abc, importlib.util

        class Loader(importlib.abc.Loader):
            def create_module(self, spec):
                return None

            def exec_module(self, module):
                seen["answer"] = ctypes.util.find_library("portaudio")

        class Finder(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path, target=None):
                if name == "sounddevice":
                    return importlib.util.spec_from_loader(name, Loader())

        before = ctypes.util.find_library
        sys.meta_path.insert(0, Finder())
        try:
            sys.platform, sys.prefix = "linux", d
            sdmod.import_sounddevice()
        finally:
            sys.platform, sys.prefix = real_platform, real_prefix
            sys.meta_path.pop(0)
            sys.modules.pop("sounddevice", None)
        check("loader answers find_library('portaudio') with the vendored lib",
              seen.get("answer") == str(lib))
        check("real find_library is restored", ctypes.util.find_library is before)
        check("no vendored lib off Linux", (sdmod.vendored_portaudio() is None)
              if not sys.platform.startswith("linux") else True)


def test_bundle():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        built = d / "build" / "libportaudio.so.2.0.0"
        built.parent.mkdir()
        built.write_bytes(b"\x7fELF")
        tree = d / "runtime"
        tree.mkdir()
        rt.bundle_linux_portaudio(tree, lambda m: None, {rt.LINUX_PORTAUDIO_ENV: str(built)})
        check("library lands at lib/libportaudio.so.2",
              (tree / rt.LINUX_PORTAUDIO_DEST).read_bytes() == b"\x7fELF")
        for env in ({}, {rt.LINUX_PORTAUDIO_ENV: str(d / "nope")}):
            try:
                rt.bundle_linux_portaudio(tree, lambda m: None, env)
                check("refuses without a built library", False)
            except rt.TreeError:
                check("refuses without a built library", True)
        check("ALSA is in the base set so the closure check accepts it",
              "libasound.so" in rt.UBUNTU_2204_BASE_LIBS)


test_loader()
test_bundle()
sys.exit(1 if FAILS else 0)
