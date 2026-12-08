"""`conversation.history` and `conversation.fresh` — the client's window
onto the turn log, and its one manual control over what the model
remembers.
T5. Reads
`storage/sessions.py`'s day files directly — no vault, no memory system —
so it is registered independent of both (`session.py:_state_wire_conversation`)
for the same reason `shell`/`account` are: a session whose vault never
boots still has a conversation to page.

Turn text is rendered into the terminal's own grammar here, on the server
(`ui.render_turn_text`), so the client parses one grammar for history that
it already parses for a live line, rather than a second shape invented for
this query alone (§4.3).

T7 adds `conversation.fresh` beside it — the backend half of the `New
conversation` button (§4.2); the button itself is T8. Both live in this
one module because both are the client's whole vocabulary for
"conversation", never because a command and a query are the same kind of
thing.
"""
from __future__ import annotations

from typing import Any, Callable

from pydantic import BaseModel, Field

from .storage import sessions as session_log
from .ui import render_turn_text

#: §7.5: "reads at most the newest 30 day files."
HISTORY_DAYS = 30


class HistoryParams(BaseModel):
    #: `None` means "the session's own current conversation" — resolved by
    #: the `current_conv` callable `register()` is handed, not frozen at
    #: registration time (a swap or a fresh start changes which id that is
    #: without this query ever being re-registered).
    conv: str | None = None
    before_seq: int | None = None
    limit: int = Field(default=200, ge=1, le=200)


def _is_note(r: dict[str, Any]) -> bool:
    """A row that is a harness note to the assistant, not the conversation.
    Flagged rows, every `system` row (only `_send_turn` writes them, from
    turns the machine composed), and — for rows written before the flag
    existed — a `user` row that is one bracketed block."""
    if r.get("note") or r.get("who") == "system":
        return True
    t = str(r.get("text") or "").strip()
    return r.get("who") == "user" and t.startswith("[") and t.endswith("]")


def _turn_row(r: dict[str, Any]) -> dict[str, Any]:
    who = str(r.get("who") or "")
    row: dict[str, Any] = {
        "seq": int(r.get("seq", 0)),
        "at": str(r.get("at") or ""),
        "who": who,
        "text": render_turn_text(who, str(r.get("text") or "")),
    }
    if r.get("cut"):
        row["cut"] = True
    return row


def register(reg, current_conv: Callable[[], str],
             start_fresh: Callable[[str], dict[str, Any]] | None = None) -> None:
    """`start_fresh` is `Session._start_fresh` (T7) — `None` only in a
    caller that hasn't wired it yet (there is none today; the parameter
    stays optional so a test can register just the query, as T5's own
    tests already do)."""
    @reg.query("conversation.history", params=HistoryParams)
    def conversation_history(p: HistoryParams) -> dict[str, Any]:
        conv = p.conv or current_conv()
        if not conv:
            return {"conv": "", "turns": [], "has_more": False,
                    "started_at": ""}
        # A silent turn ran while nobody was listening (pause-spec §11.1):
        # its row stays in the ledger for the dreamer, but it was never
        # said to the user, so it never comes back into the pane. Filtered
        # before paging, so `limit` still counts turns the user can see.
        all_rows = [r for r in session_log.conversation_rows(
                        conv, days=HISTORY_DAYS) if not r.get("silent") and not _is_note(r)]
        page_source = all_rows
        if p.before_seq is not None:
            page_source = [r for r in all_rows
                          if int(r.get("seq", -1)) < p.before_seq]
        has_more = len(page_source) > p.limit
        page = page_source[-p.limit:] if p.limit else page_source
        # pages shown on a turn ride on its row as stub payloads
        # (vori/pages/history.py); never fatal to the history itself
        try:
            from .pages import history as page_history
            page_stubs = page_history.stubs_for(conv)
        except Exception:                   # noqa: BLE001
            page_stubs = {}
        turns = []
        for r in page:
            row = _turn_row(r)
            if page_stubs.get(row["seq"]):
                row["components"] = page_stubs[row["seq"]]
            turns.append(row)
        result: dict[str, Any] = {
            "conv": conv,
            "turns": turns,
            "has_more": has_more,
            "started_at": str(all_rows[0].get("at") or "") if all_rows else "",
        }
        from . import continuity
        previous = continuity.read().get("previous") or {}
        if previous.get("conversation_id") == conv and "ended_at" in previous:
            result["ended_at"] = previous["ended_at"]
        return result

    if start_fresh is not None:
        @reg.command("conversation.fresh")
        def conversation_fresh(_params: dict) -> dict[str, Any]:
            return start_fresh("fresh")

