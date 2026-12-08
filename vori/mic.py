"""The microphone permission, as the OS answers it — handed back to
onboarding (§2.11.6, FR-31, ADR 0036).

One call, `report()`: ask the platform's `MicPermission` and publish the
answer through the **existing** `machinepen.note_mic_permission` writer —
the same one `browser_audio.py`'s `_set_state` used before ADR 0036 made
local desktop audio native and left `machine.mic_permission` with no
writer. This is that writer's replacement, not a second one.
"""
from __future__ import annotations

from .capability import is_absent
from .platform import select as platform_select
from .platform import services as platform_services
from .platform.services import MicState  # noqa: F401 -- re-export

__all__ = ["MicState", "report"]


def _service():
    return platform_select.use(platform_services.MIC_PERMISSION)


def report(service=None) -> MicState | None:
    """Ask the OS and publish the answer to `machine.mic_permission`.

    Returns the `MicState` asked, or `None` on a machine with no
    implementation — the field is left at whatever it already held, rather
    than being overwritten with a guess nobody made.

    `service` is a test seam: the real call always asks the selector.
    """
    svc = _service() if service is None else service
    if is_absent(svc):
        return None
    state = svc.state()
    from .state import machinepen
    machinepen.note_mic_permission(state.state, state.hint)
    return state
