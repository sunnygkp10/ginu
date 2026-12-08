"""The query/command registry (memory spec §9.3) — a registry, not a
framework.

**State carries what the UI needs to render a list and react to change.
Everything a click reveals is a query. Everything a click does is a
command.** Queries are idempotent request/response over the same socket,
freely retried; commands change something and ride the existing act/ack
door (idempotent by id via the server's replay cache), so the server
exposes every registered command as an act adapter.

Handlers are sync callables (this server is thread-per-connection, not
asyncio); params validate through an optional pydantic model, results may
be pydantic models (dumped) or plain dicts. Errors carry a code from the
small enum; timeouts run the handler on a worker so the connection thread
is never wedged past the budget.
"""
from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

ERROR_CODES = ("not_found", "conflict", "invalid", "unavailable", "internal")

QUERY_TIMEOUT_S = 10.0
COMMAND_TIMEOUT_S = 30.0


class HandlerError(Exception):
    """Raise from a handler to answer with a coded error."""

    def __init__(self, code: str, message: str):
        if code not in ERROR_CODES:
            code = "internal"
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class _Entry:
    name: str
    handler: Callable[..., Any]
    params_model: type[BaseModel] | None
    timeout: float


class Registry:
    def __init__(self) -> None:
        self.queries: dict[str, _Entry] = {}
        self.commands: dict[str, _Entry] = {}
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="sqc")

    # ── registration ─────────────────────────────────────────────────

    def query(self, name: str, *, params: type[BaseModel] | None = None,
              timeout: float = QUERY_TIMEOUT_S):
        def deco(fn):
            self.queries[name] = _Entry(name, fn, params, timeout)
            return fn
        return deco

    def command(self, name: str, *, params: type[BaseModel] | None = None,
                timeout: float = COMMAND_TIMEOUT_S):
        def deco(fn):
            self.commands[name] = _Entry(name, fn, params, timeout)
            return fn
        return deco

    # ── dispatch ─────────────────────────────────────────────────────

    def run_query(self, name: str, params: dict[str, Any]) -> Any:
        entry = self.queries.get(name)
        if entry is None:
            raise HandlerError("not_found", f"no such query: {name!r}")
        return self._run(entry, params)

    def run_command(self, name: str, params: dict[str, Any]) -> Any:
        entry = self.commands.get(name)
        if entry is None:
            raise HandlerError("not_found", f"no such command: {name!r}")
        return self._run(entry, params)

    def _run(self, entry: _Entry, params: dict[str, Any]) -> Any:
        arg: Any = params
        if entry.params_model is not None:
            try:
                arg = entry.params_model.model_validate(params or {})
            except ValidationError as e:
                raise HandlerError("invalid", str(e))
        future = self._pool.submit(entry.handler, arg)
        try:
            result = future.result(timeout=entry.timeout)
        except HandlerError:
            raise
        except concurrent.futures.TimeoutError:
            raise HandlerError("unavailable",
                              f"{entry.name} timed out after {entry.timeout:g}s")
        except Exception as e:  # noqa: BLE001
            raise HandlerError("internal", f"{e.__class__.__name__}: {e}")
        if isinstance(result, BaseModel):
            return result.model_dump()
        return result


#: The default registry the server attaches and handlers import.
REGISTRY = Registry()
query = REGISTRY.query
command = REGISTRY.command
