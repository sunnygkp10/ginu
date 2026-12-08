"""Linux implementations of the platform seam's services (T2.3, §1.2).

One module per service, each importable on any machine — including this
one, which is never Linux. `available()` and the methods that need an OS
library or binary (`fcntl`, `pactl`, `systemd-inhibit`) do the checking and
the importing; nothing at module scope assumes it is running here.
"""
from __future__ import annotations
