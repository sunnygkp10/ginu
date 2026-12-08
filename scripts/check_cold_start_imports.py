"""Proves the module set a cold start actually touches imports cleanly.
For CI's install-and-import layer (layer 1). `import vori` alone is nearly free
(vori/__init__.py is a version string), so it is not the test: the real
question is whether the seams that select an inference backend and an OS
service actually import and construct on *this* platform, the way a real boot
would ask them to.

`vori.inference.select.choose_all()` and `vori.platform.select.choose_all()`
are safe to call unconditionally by the seams' own contract (both modules'
docstrings): a candidate that is not built yet, or a machine that genuinely
lacks something, comes back as `Absent` with a reason -- never a raise.
Only a module that IS in the tree and breaks on import, or a backend whose
build() raises, turns into an exception here, and that is exactly the bug
this script exists to catch before a person does.

Nothing here downloads a model. Every backend's `available()` checks for a
package import and a local weights directory (`~/.vori/models/...`); an
empty or missing one is an honest "no", not a fetch (T4.1's stt_ct2.py is
the clearest example). This script never touches vori/inference/weights.py.

    python scripts/check_cold_start_imports.py
"""
from __future__ import annotations

import sys


def main() -> int:
    import vori  # noqa: F401 -- proves the package itself imports
    import vori.config  # noqa: F401 -- what vori/__main__.py imports first

    from vori.inference import select as inf_select
    from vori.platform import select as plat_select

    print(f"vori {vori.__version__}")

    print("\ninference roles:")
    for role, sel in inf_select.choose_all().items():
        print(f"  {role}: {sel.describe()}")

    print("\nplatform services:")
    for service, sel in plat_select.choose_all().items():
        print(f"  {service}: {sel.describe()}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
