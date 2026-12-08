"""The installation-identifier reset act. The usage-statistics consent itself
is `settings.reporting`, written only by the onboarding acts."""

from __future__ import annotations


def register(server) -> None:
    """Register the identifier reset; there is no second statistics switch."""

    def reset_installation(_p):
        from ..installation import reset_installation as reset
        reset()
        return True, "installation identifier reset"

    server.register_act("reset_installation", reset_installation)
