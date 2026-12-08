"""Windows implementations of the platform seam's services (T2.3, §1.2).

One module per service, each importable on any machine — including this
one, which is never Windows. The rule is `select.py`'s: the OS-specific
library (`winreg`, `msvcrt`, `comtypes`) is imported inside `available()`
and inside the methods that need it, never at module scope, so a Mac or
Linux process can `import vori.platform.windows.<service>` without
touching a library that does not exist here.
"""
from __future__ import annotations
