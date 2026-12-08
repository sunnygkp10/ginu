"""Shared single-flight transport for best-effort background delivery.

The voice path may admit work, but it never performs network I/O.  One daemon
thread owns delivery for each sender, overlapping attempts are refused, and a
failure is observable only through an in-memory count.
"""
from __future__ import annotations

import json
import threading
import urllib.request
from collections.abc import Callable
from typing import Any, Generic, TypeVar


TIMEOUT_S = 3.0

Item = TypeVar("Item")
Delivery = Callable[[Item], None]


def post_json(
    url: str,
    payload: dict[str, Any],
    timeout_s: float = TIMEOUT_S,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """POST compact JSON with one short timeout covering connect and reads."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(request, timeout=timeout_s) as response:  # noqa: S310
        response_body = response.read()
    if not response_body:
        return {}
    decoded = json.loads(response_body)
    return decoded if isinstance(decoded, dict) else {}


class BackgroundSender(Generic[Item]):
    """A one-thread, one-slot, no-retry background sender."""

    def __init__(
        self,
        deliver: Delivery[Item],
        *,
        name: str,
        on_success: Callable[[Item], None] | None = None,
    ) -> None:
        self._deliver = deliver
        self._name = name
        self._on_success = on_success
        self._condition = threading.Condition()
        self._pending: Item | None = None
        self._in_flight = False
        self._stopping = False
        self._thread: threading.Thread | None = None
        self.failures = 0

    @property
    def occupied(self) -> bool:
        with self._condition:
            return self._pending is not None or self._in_flight

    def start(self) -> bool:
        with self._condition:
            if self._thread is not None:
                return False
            self._thread = threading.Thread(
                target=self._run, name=self._name, daemon=True
            )
            self._thread.start()
            return True

    def send(self, item: Item) -> bool:
        """Admit one attempt; refuse rather than queue behind another one."""
        with self._condition:
            if (
                self._thread is None
                or self._stopping
                or self._pending is not None
                or self._in_flight
            ):
                return False
            self._pending = item
            self._condition.notify()
            return True

    def stop_for_tests(self, timeout: float = 1.0) -> None:
        with self._condition:
            self._stopping = True
            self._pending = None
            self._condition.notify()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _run(self) -> None:
        while True:
            with self._condition:
                while self._pending is None and not self._stopping:
                    self._condition.wait()
                if self._stopping:
                    return
                item = self._pending
                self._pending = None
                self._in_flight = True
            assert item is not None
            try:
                self._deliver(item)
            except Exception:  # noqa: BLE001 - delivery failures stay local
                self.failures += 1
            else:
                if self._on_success is not None:
                    try:
                        self._on_success(item)
                    except Exception:  # noqa: BLE001 - never escape the daemon
                        self.failures += 1
            finally:
                with self._condition:
                    self._in_flight = False
                    self._condition.notify_all()
