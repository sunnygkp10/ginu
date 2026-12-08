"""Anonymous usage-statistics delivery, isolated from the voice path.

There is deliberately no logging in this module. Delivery is best-effort:
one daemon owns all network work, overlapping attempts are dropped, and a
failure increments only the sender instance's in-memory counter.
"""

from __future__ import annotations

import platform
import random
import threading
import time
from collections.abc import Callable

from . import __version__, installation
from .background_transport import BackgroundSender, TIMEOUT_S, post_json
from .config import CFG
from .state import runtime


ENDPOINT = f"{CFG.API_BASE_URL}/api/stats"
HEARTBEAT_S = 10 * 60
JITTER_S = 60

Transport = Callable[[str, dict, float], object]


def _allowed() -> bool:
    """Read the one consent field at delivery time; uncertainty means no send.

    The field is `settings.reporting`, the first-run record's answer as the
    gate and Settings › Data write it. It counts only when the person
    answered (`decided_at` set) and said yes; a legacy `settings.statistics`
    switch is never consulted, so an install that carried `on: True` without
    an act of the user's is treated as not consented.
    """
    try:
        if not CFG.STATS:
            return False
        rt = runtime.get()
        if rt is None:
            return False
        settings, _version = rt.snapshot("settings")
        choice = settings.get("reporting") or {}
        return choice.get("enabled") is True and bool(choice.get("decided_at"))
    except Exception:  # noqa: BLE001 - the disclosure gate must fail closed
        return False


def _os_family() -> str:
    family = {"Darwin": "macos", "Windows": "windows", "Linux": "linux"}.get(
        platform.system()
    )
    if family is None:
        raise ValueError("unsupported operating-system family")
    return family


class StatisticsSender:
    """A single-flight, no-retry, no-queue statistics sender."""

    def __init__(
        self,
        *,
        transport: Transport = post_json,
        allowed: Callable[[], bool] = _allowed,
        get_install_id: Callable[[], str] = installation.install_id,
        now_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
        os_family: Callable[[], str] = _os_family,
        jitter: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._transport = transport
        self._allowed = allowed
        self._get_install_id = get_install_id
        self._now_ms = now_ms
        self._os_family = os_family
        self._jitter = jitter
        self._condition = threading.Condition()
        self._stopping = False
        self._thread: threading.Thread | None = None
        self._sender = BackgroundSender[str](
            self._deliver, name="statistics-transport"
        )

    @property
    def failures(self) -> int:
        return self._sender.failures

    @property
    def _in_flight(self) -> bool:
        return self._sender.occupied

    def start(self) -> bool:
        """Admit the boot report and return before any transport work begins."""
        with self._condition:
            if self._thread is not None:
                return False
            self._sender.start()
            self._thread = threading.Thread(
                target=self._run, name="statistics-scheduler", daemon=True
            )
            self._thread.start()
            self._sender.send("start")
            return True

    def send(self, event: str) -> bool:
        """Admit one attempt, dropping it if another occupies the sender."""
        if event not in {"start", "heartbeat", "end"}:
            raise ValueError(f"unknown statistics event: {event}")
        with self._condition:
            if self._thread is None or self._stopping:
                return False
            return self._sender.send(event)

    def end(self) -> bool:
        """Request a clean-shutdown report unless an attempt is outstanding."""
        with self._condition:
            if self._thread is None or self._stopping:
                return False
            self._stopping = True
            admitted = self._sender.send("end")
            self._condition.notify()
            return admitted

    def stop_for_tests(self, timeout: float = 1.0) -> None:
        """Stop without an end report; only tests need this lifecycle."""
        with self._condition:
            self._stopping = True
            self._condition.notify()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
        self._sender.stop_for_tests(timeout)

    def _run(self) -> None:
        while True:
            with self._condition:
                if self._condition.wait(self._heartbeat_delay_s()):
                    if self._stopping:
                        return
                elif not self._stopping:
                    self._sender.send("heartbeat")
                if self._stopping:
                    return

    def _heartbeat_delay_s(self) -> float:
        return HEARTBEAT_S + self._jitter(-JITTER_S, JITTER_S)

    def _deliver(self, event: str) -> None:
        if not self._allowed():
            return
        payload = {
            "v": 1,
            "install_id": self._get_install_id(),
            "event": event,
            "at_ms": self._now_ms(),
            "app_version": __version__,
            "os": self._os_family(),
        }
        self._transport(ENDPOINT, payload, TIMEOUT_S)
