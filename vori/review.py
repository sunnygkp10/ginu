"""The review layer: conversational review with selection as the address.

The distinguishing idea of the design (spec §6): highlighting a span makes
the referent of "why did you do this?" unambiguous, in code and prose
alike. This module is the deterministic half — sessions, leases, anchors,
the span rewrite, accept/abandon/timeout. What to SAY about a span stays
the model's job; the anchor rides into its context as a bracketed fact.
Mechanics locked by the spec and rulings:
- entry takes a lease on every reviewed file (one session, many files —
  "approve half a change" is not a thing);
- only completed work is reviewable;
- rewrites apply against the content seen at open — if the file moved
  underneath, refuse rather than clobber (§6.6);
- accept releases and feeds a short summary back into the producing
  agent's context so it learns (§6.7); abandon undoes the REVIEW'S own
  rewrites (the worker's work is not silently destroyed — discarding it
  wholesale is a human's git decision, stated here once);
- idle reviews expire out loud (R9, 30 minutes);
- comments: typed comments and flags on spans,
  kept in `review_comments` on disk — cleared by accept/abandon, kept by
  defer, the timeout and a restart; a bare selection is silent;
- defer (reviewdefer brief) is the third door: releases the
  lease and closes the surface exactly like abandon, but touches nothing
  on disk and teaches the producing agent nothing — it parks the review
  in `review_queue`, durable across a restart, until it is reopened and
  actually decided.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import threading

from . import clock
from . import review_comments
from . import review_queue
from . import winproc
from .state import runtime as state_runtime
from .state.leases import LeaseTable


def _sha(path: str) -> str:
    try:
        return hashlib.sha256(open(path, "rb").read()).hexdigest()
    except OSError:
        return ""


class ReviewManager:
    def __init__(self, pool, announce, notify_agent) -> None:
        """announce(text) speaks/queues one line; notify_agent(label, text,
        hashes, originals) delivers a bracketed note into that agent's
        context — `hashes` maps each reviewed file's full path to the
        content hash (`"sha256:" + hex`) the review itself last left
        there, for a vault-file accept's drift check; `originals` maps
        the same paths to the file's content as it stood when the review
        opened, for a vault-file accept's own before/after checks (e.g.
        the agent-body edit's AG-6 lock, agentedit/B3). `notify_agent`
        raising is how a vault-file accept refuses (agentedit/B4) —
        `accept()` catches it and leaves the review open rather than
        clearing state for a commit that never happened."""
        self.pool = pool
        self.announce = announce
        self.notify_agent = notify_agent
        self.table = LeaseTable(on_expire=self._expired)
        self._lock = threading.Lock()
        self._active: dict | None = None      # one review at a time, for now
        self._n = 0
        self._writer = None
        rt = state_runtime.get()
        if rt is not None:
            self._writer = rt.claim("review", by="review")
        self._sweeper = threading.Thread(target=self._sweep_loop,
                                         name="review-sweep", daemon=True)
        self._sweeper.start()
        # seed the browser with whatever survived from a prior session —
        # review_queue.PATH is read fresh, so a restart or a context swap
        # shows the same parked chips without anyone re-deferring anything.
        self._publish("review_pending_changed")

    # -- slice ---------------------------------------------------------------

    def _publish(self, kind: str = "review_changed") -> None:
        w = self._writer
        if w is None:
            return
        with self._lock:
            active = dict(self._active) if self._active else {}
            active.pop("originals", None)
            active.pop("hashes", None)
            active.pop("comments_asked", None)
            active.pop("comments_next", None)
            if "comments" in active:
                active["comments"] = [dict(c) for c in active["comments"]]
            lease_paths = sorted(active.get("paths", []))
        pending = self._live_pending()
        w.update(lambda d: d.update(active=active, lease_paths=lease_paths,
                                    pending=pending),
                 kind=kind, payload={"id": active.get("id", "")})

    def _live_pending(self) -> list[dict]:
        """`review_queue.list_items()`, reconciled against the registry it
        deliberately doesn't track (review_queue.py's own docstring) — a
        task-targeted entry whose record archived or reopened out from
        under it is dead, and a chip must never outlive what it points at.
        Runs on every publish, so a stale entry self-heals here whether the
        session just booted or has been up for days (review-deferral-stuck.
        md §7A.2).
        Also where a parked review ages out (reviewstuck):
        `review_queue.expire()` drops anything past its TTL first, so the
        heading can never hold a chip that outlived the person's memory of
        parking it. Same argument as the reconciliation above — this is the
        one line where the browser's chip row and the durable file are made
        to agree, so it is the line to do it on."""
        for gone in review_queue.expire():
            review_comments.delete(gone.get("key", ""))
        with self._lock:
            open_key = self._active["agent"] if self._active else ""
        review_comments.expire(keep=open_key)
        items = review_queue.list_items()
        live = []
        for item in items:
            target = item.get("target") or {}
            if target.get("type") == "task":
                rec = (self.pool.store.load(target.get("label", ""))
                       if self.pool is not None else None)
                if rec is None or not rec.worktree_path:
                    review_queue.pop(item["key"])
                    review_comments.delete(item["key"])
                    continue
            live.append(item)
        return live

    def reconcile_pending(self) -> None:
        """The janitor's hook into the same reconciliation `_publish` does
        on every review event — called from its sweep so a chip dies even
        during a long, quiet session where nothing else touches the review
        slice."""
        self._publish("review_pending_changed")

    # -- parking (reviewdefer) -------------------------------------------------

    def _pending_target(self, a: dict) -> tuple[str, str, dict]:
        """(label, display, target) for the chip — `label` and `key` are the
        same string: the review's own identity, `a["agent"]`."""
        agent = a["agent"]
        if not agent.startswith("vori:"):
            display = agent
            if self.pool is not None:
                try:
                    rec = self.pool.store.load(agent)
                    if rec is not None and rec.title:
                        display = rec.title
                except Exception:
                    pass
            return agent, display, {"type": "task", "label": agent}
        rel = agent[len("vori:"):]
        parts = rel.split("/")
        if len(parts) == 3 and parts[0] == "projects" and parts[2].endswith(".md"):
            project, stage = parts[1], parts[2][:-3]
            return agent, f"{project} · {stage}", {
                "type": "work", "project": project, "stage": stage}
        scope, _, name = rel.rpartition("/")
        return agent, rel, {"type": "work_file", "scope": scope, "name": name}

    # -- entry ---------------------------------------------------------------

    def open_for_agent(self, label: str) -> tuple[bool, str, dict | None]:
        if self.pool is None:
            return False, "workers are off", None
        w = self.pool.get(label)
        rec = w.rec if w is not None else self.pool.store.load(label)
        if rec is None:
            review_queue.pop(label)
            self._publish("review_pending_changed")
            return False, f"no agent {label!r}", None
        if rec.status not in ("finished", "cancelled", "failed", "orphaned"):
            return False, ("only completed work is reviewable — this task "
                           "is still moving"), None
        root = os.path.expanduser(rec.worktree_path or "")
        if not root or not os.path.isdir(root):
            review_queue.pop(label)
            self._publish("review_pending_changed")
            return False, "this task has no worktree to review", None
        changed = self._changed_files(root, rec.base_commit)
        if not changed:
            return False, "nothing changed on disk — nothing to review", None
        with self._lock:
            if self._active is not None:
                return False, (f"a review of "
                               f"'{self._active['agent']}' is already open — "
                               "finish or abandon it first"), None
            self._n += 1
            rid = f"rev_{self._n}"
            paths = [os.path.join(root, f) for f in changed]
            self.table.acquire(rid, paths)
            self._active = {
                "id": rid, "agent": label, "root": root,
                "base_version": rec.base_commit or "worktree",
                "files": [{"path": f, "kind": self._kind(root, f)}
                          for f in changed],
                "paths": paths,
                "selection": {},
                "opened_at": clock.wall(),
                "hashes": {p: _sha(p) for p in paths},
                "originals": {p: self._read(p) for p in paths},
                "rewritten": [],
            }
            self._restore_comments(self._active)
        review_queue.pop(label)     # reopened — no longer just parked
        self._publish("review_opened")
        return True, rid, self.view()

    def open_for_file(self, path: str, *, agent: str,
                      base_version: str = "vault") -> tuple[bool, str, dict | None]:
        """D11: a stage transition IS a review. One vault file, the same
        surface, the same lease; `agent` names who wrote the draft (for a
        stage file, `vori:<project>/<stage>`) so accept can route the
        lesson — and the commit — to the right place."""
        full = os.path.abspath(os.path.expanduser(path))
        if not os.path.isfile(full):
            return False, f"no file at {path}", None
        root, name = os.path.split(full)
        with self._lock:
            if self._active is not None:
                return False, (f"a review of "
                               f"'{self._active['agent']}' is already open — "
                               "finish or abandon it first"), None
            self._n += 1
            rid = f"rev_{self._n}"
            self.table.acquire(rid, [full])
            self._active = {
                "id": rid, "agent": agent, "root": root,
                "base_version": base_version,
                "files": [{"path": name, "kind": "document"}],
                "paths": [full],
                "selection": {},
                "opened_at": clock.wall(),
                "hashes": {full: _sha(full)},
                "originals": {full: self._read(full)},
                "rewritten": [],
            }
            self._restore_comments(self._active)
        review_queue.pop(agent)     # reopened — no longer just parked
        self._publish("review_opened")
        return True, rid, self.view()

    def _changed_files(self, root: str, base_commit: str) -> list[str]:
        files: list[str] = []
        try:
            if base_commit:
                r = subprocess.run(
                    ["git", "-C", root, "diff", "--name-only", base_commit],
                    capture_output=True, text=True, timeout=15,
                    creationflags=winproc.creationflags())
                if r.returncode == 0:
                    files += [f for f in r.stdout.splitlines() if f.strip()]
            r = subprocess.run(["git", "-C", root, "status", "--porcelain"],
                               capture_output=True, text=True, timeout=15,
                               creationflags=winproc.creationflags())
            if r.returncode == 0:
                for line in r.stdout.splitlines():
                    name = line[3:].strip()
                    if name and name not in files:
                        files.append(name)
        except Exception:
            pass
        return [f for f in files
                if os.path.isfile(os.path.join(root, f))][:40]

    @staticmethod
    def _kind(root: str, relpath: str) -> str:
        # versioned → diff; brand new → document (spec §6.5)
        try:
            r = subprocess.run(
                ["git", "-C", root, "ls-files", "--error-unmatch", relpath],
                capture_output=True, timeout=10,
                creationflags=winproc.creationflags())
            return "diff" if r.returncode == 0 else "document"
        except Exception:
            return "document"

    @staticmethod
    def _read(path: str) -> str:
        try:
            return open(path, encoding="utf-8").read()
        except OSError:
            return ""

    # -- reading -------------------------------------------------------------

    def view(self) -> dict:
        with self._lock:
            if self._active is None:
                return {}
            a = dict(self._active)
        return {"id": a["id"], "agent": a["agent"],
                "base_version": a["base_version"], "files": a["files"],
                "selection": a["selection"], "rewritten": a["rewritten"],
                "comments": [dict(c) for c in a["comments"]],
                "comment_mode": a["comment_mode"]}

    def file_payload(self, relpath: str) -> tuple[bool, str, dict | None]:
        with self._lock:
            if self._active is None:
                return False, "no review is open", None
            a = self._active
        full = os.path.join(a["root"], relpath)
        entry = next((f for f in a["files"] if f["path"] == relpath), None)
        if entry is None:
            return False, f"{relpath!r} is not part of this review", None
        self.table.touch(a["id"])
        if entry["kind"] == "diff" and a["base_version"] != "worktree":
            try:
                r = subprocess.run(
                    ["git", "-C", a["root"], "diff", a["base_version"],
                     "--", relpath],
                    capture_output=True, text=True, timeout=15,
                    creationflags=winproc.creationflags())
                if r.returncode == 0 and r.stdout:
                    return True, "", {"kind": "diff", "path": relpath,
                                      "text": r.stdout[:120_000]}
            except Exception:
                pass
        return True, "", {"kind": "document", "path": relpath,
                          "text": self._read(full)[:120_000]}

    # -- selection → conversation (§6.6 steps 1–3) ----------------------------

    def select(self, relpath: str, start: int, end: int) -> tuple[bool, str]:
        """Record where the user is pointing. SILENT (padcomments §3.2): a bare
        selection pushes nothing to the outbound queue — the user selects text in
        order to comment on it, and a wake-up per selection would defeat
        typing quietly. The anchor rides the per-turn marker as
        `pointing: <file>:N–M` (see `marker`), so if the user then speaks, Ginu has
        the span. An empty path or a non-positive start clears it."""
        with self._lock:
            if self._active is None:
                return False, "no review is open"
            start, end = int(start), int(end)
            if not relpath or start < 1:
                self._active["selection"] = {}
                a = self._active
            else:
                self._active["selection"] = {"path": relpath,
                                             "start_line": start,
                                             "end_line": max(start, end)}
                a = self._active
        self.table.touch(a["id"])
        self._publish()
        if not relpath or start < 1:
            return True, "selection cleared"
        return True, f"anchored to {relpath}:{start}–{end}"

    # -- the rewrite (§6.6 step 4) --------------------------------------------

    def rewrite(self, relpath: str, start: int, end: int,
                new_text: str) -> tuple[bool, str]:
        with self._lock:
            if self._active is None:
                return False, "no review is open"
            a = self._active
        full = os.path.join(a["root"], relpath)
        if full not in a["hashes"]:
            return False, f"{relpath!r} is not part of this review"
        current = _sha(full)
        known = a["hashes"][full]
        if current != known:
            return False, ("the file changed underneath the review — "
                           "refusing rather than clobbering (§6.6)")
        lines = self._read(full).splitlines()
        start, end = int(start), int(end)
        if not (1 <= start <= end <= len(lines) + 1):
            return False, f"lines {start}–{end} are out of range"
        new_lines = new_text.splitlines()
        lines[start - 1:end] = new_lines
        from .state.disk import write_text_atomic
        write_text_atomic(full, "\n".join(lines) + "\n")
        with self._lock:
            a["hashes"][full] = _sha(full)
            a["rewritten"].append({"path": relpath, "start_line": start,
                                   "end_line": start + len(new_lines) - 1,
                                   "at": clock.wall()})
            if a["comments"]:
                review_comments.shift(a["comments"], relpath, start, end,
                                      len(new_lines))
                self._persist_comments(a)
        self.table.touch(a["id"])
        self._publish("review_rewritten")
        return True, f"rewrote {relpath}:{start}–{end}"

    # -- exits (§6.7) ---------------------------------------------------------

    def accept(self, summary: str = "") -> tuple[bool, str]:
        with self._lock:
            if self._active is None:
                return False, "no review is open"
            a = self._active
        note = summary.strip() or ("the changes were reviewed and accepted — "
                                   "proceed")
        # the file's last-known-good hash (what the review itself left on
        # disk) rides along so a vault-file accept can refuse rather than
        # commit blind if the file drifted underneath the review — the
        # accept-time counterpart to rewrite()'s and abandon()'s guard.
        hashes = {p: f"sha256:{h}" for p, h in a["hashes"].items()}
        originals = dict(a["originals"])
        # the lesson travels: the producing agent hears WHY (§6.7). This
        # can raise — a vault-file accept (agent body, trigger, a stage)
        # validates before it commits, and a refusal propagates as an
        # exception rather than a quiet no-op. State only clears below, on
        # success: agentedit/B4 found that clearing it FIRST (as this used
        # to) leaves a rejected accept with the lease released and the
        # slice still advertising the old review — neither open nor
        # closed. Catching here instead means a rejection leaves the
        # review exactly as it was: open, lease held, file untouched by
        # us, so the user's edit is still there to fix rather than retype.
        try:
            self.notify_agent(a["agent"], f"[review accepted: {note}]",
                              hashes, originals)
        except Exception as e:
            # A deliberate refusal carries `.message` (state.registry's
            # HandlerError, which is what a vault-file accept raises) and
            # is already written for the person who has to fix the edit —
            # it goes to the scratchpad verbatim, with no class name in
            # front of it. Anything else is a bug, not a verdict on the
            # edit, so it keeps the type: "HandlerError: slug cannot be
            # changed" reads as vori's fault, "AttributeError: ..." is the
            # one case where naming the type is the useful half.
            refusal = getattr(e, "message", None)
            return False, refusal or f"{e.__class__.__name__}: {e}"
        with self._lock:
            if self._active is a:
                self._active = None
        review_comments.delete(a["agent"])      # decided: its comments go
        self.table.release(a["id"])
        self._publish("review_closed")
        return True, f"accepted — '{a['agent']}' has the summary"

    def abandon(self) -> tuple[bool, str]:
        with self._lock:
            if self._active is None:
                return False, "no review is open"
            a, self._active = self._active, None
        review_comments.delete(a["agent"])      # decided: its comments go
        # undo the REVIEW'S OWN rewrites; the worker's work stays. Only
        # paths the review actually rewrote are candidates — a file it
        # never touched has nothing of its own to undo. And for those,
        # restore only if the bytes are still exactly what the review
        # itself last left (a["hashes"]), the same guard rewrite() already
        # applies at the top of this file (§6.6) — if something else wrote
        # the file since, leave it alone rather than clobbering it.
        from .state.disk import write_text_atomic
        rewritten_paths = {os.path.join(a["root"], r["path"])
                           for r in a["rewritten"]}
        restored = 0
        skipped = 0
        for path in rewritten_paths:
            original = a["originals"].get(path)
            if original is None:
                continue
            if _sha(path) != a["hashes"].get(path):
                skipped += 1
                continue
            try:
                write_text_atomic(path, original)
                restored += 1
            except Exception:
                pass
        self.table.release(a["id"])
        self._publish("review_closed")
        if not rewritten_paths:
            return True, "abandoned — the review made no edits, nothing to undo"
        parts = []
        if restored:
            parts.append(f"{restored} file(s) restored")
        if skipped:
            parts.append(f"{skipped} file(s) left alone — changed underneath "
                         "the review")
        return True, "abandoned — " + ", ".join(parts)

    def defer(self) -> tuple[bool, str]:
        """The third door (reviewdefer brief §1): release the lease and
        close the surface exactly like abandon, but leave the tree
        untouched and the producing agent uninformed — only accept
        teaches it anything. The review is parked, not decided, so it
        goes on the durable list instead of vanishing."""
        with self._lock:
            if self._active is None:
                return False, "no review is open"
            a, self._active = self._active, None
        self.table.release(a["id"])
        self._persist_comments(a)       # restamp: ages out with the chip
        label, display, target = self._pending_target(a)
        review_queue.put(label, label=label, display=display, target=target)
        self._publish("review_closed")
        return True, f"parked — {display} is on the scratchpad until you come back to it"

    def forget(self, key: str) -> tuple[bool, str]:
        """The chip row's own × (reviewstuck): drop ONE parked
        review by hand, without waiting for the TTL. The timer is the
        fallback for the chip nobody comes back to; this is for the chip the user
        is looking at and has decided against.

        Only a parked entry can be forgotten, and that is load-bearing
        rather than incidental: an OPEN review is never in this queue —
        `open_for_*` pops it on the way in — so this act structurally
        cannot leave a file lease held. A lease belongs to the open
        review's own lifecycle and is released by accept, abandon, defer or
        the R9 expiry, never from here. Removing a chip therefore costs
        exactly the chip and nothing else: defer already released the lock
        and wrote nothing to the tree."""
        entry = review_queue.pop(key)
        if entry is None:
            return False, "that review isn't parked — nothing to remove"
        review_comments.delete(key)     # the chip's × takes its comments too
        self._publish("review_pending_changed")
        display = entry.get("display") or key
        return True, f"removed {display} from the scratchpad"

    # -- inline comments ---------------------
    #
    # Comments belong to the open review. Every mutation runs under the lock,
    # persists through `review_comments`, and publishes the slice. What reaches
    # the model is decided HERE, not by the model: the first comment pushes one
    # ask, a live comment pushes its own note, a held comment pushes nothing
    # (the turn marker carries the count — see `marker`).

    def _restore_comments(self, a: dict) -> None:
        """Called on open, under the lock. A review whose comments came back
        from disk starts in `hold` and counts as already asked — the user has been
        through that question once."""
        a["comments"], a["comment_mode"] = [], "unset"
        a["comments_asked"], a["comments_next"] = False, 1
        saved = review_comments.load(a["agent"])
        if not saved or not saved["comments"]:
            return
        comments = saved["comments"]
        review_comments.check_drift(
            comments, lambda rel: self._read(os.path.join(a["root"], rel)))
        a["comments"] = comments
        a["comment_mode"], a["comments_asked"] = "hold", True
        top = max((int(str(c.get("id", "cm_0"))[3:] or 0) for c in comments),
                  default=0)
        a["comments_next"] = max(int(saved.get("next_n", 1)), top + 1)
        review_comments.save(a["agent"], comments, a["comments_next"])

    def _persist_comments(self, a: dict) -> None:
        review_comments.save(a["agent"], a["comments"], a["comments_next"])

    @staticmethod
    def _open_counts(a: dict) -> tuple[int, int]:
        n = sum(1 for c in a["comments"]
                if c["kind"] == "comment" and c["status"] == "open")
        m = sum(1 for c in a["comments"]
                if c["kind"] == "flag" and c["status"] == "open")
        return n, m

    @staticmethod
    def _plural(n: int, word: str) -> str:
        return f"{n} {word}" + ("" if n == 1 else "s")

    def comment_add(self, path: str, start: int, end: int, kind: str,
                    text: str, quote: str = "") -> tuple[bool, str, str]:
        """Returns (ok, why, id). Refuses with no open review or a path that
        is not part of it."""
        note = None
        with self._lock:
            a = self._active
            if a is None:
                return False, "no review is open", ""
            if not any(f["path"] == path for f in a["files"]):
                return False, f"{path!r} is not part of this review", ""
            if kind not in ("comment", "flag"):
                return False, "kind must be comment or flag", ""
            try:
                start, end = int(start), int(end)
            except (TypeError, ValueError):
                return False, "lines must be numbers", ""
            if not (1 <= start <= end):
                return False, f"lines {start}–{end} are out of range", ""
            text = (text or "").strip()[:review_comments.TEXT_MAX]
            if kind == "comment" and not text:
                return False, "a comment needs some text", ""
            c = review_comments.make(a["comments_next"], kind=kind, path=path,
                                     start=start, end=end, text=text,
                                     quote=quote)
            a["comments_next"] += 1
            a["comments"].append(c)
            self._persist_comments(a)
            span = f"{path} lines {start}–{end}"
            if not a["comments_asked"]:
                # exactly once per review: the ask
                a["comments_asked"] = True
                what = ("left a comment on" if kind == "comment"
                        else "flagged a section of")
                note = (f"[review {a['id']}: the user {what} {span} (typed, "
                        f"in the pad). Ask them once: wait for all their "
                        f"comments, or answer as they come?]")
            elif a["comment_mode"] == "live":
                if kind == "comment":
                    note = (f"[review {a['id']}: comment {c['id']} on {span} "
                            f"— \"{text}\" — answer it]")
                else:
                    note = (f"[review {a['id']}: flag {c['id']} on {span} — the "
                            f"user wants a proper discussion of it later"
                            + (f" — \"{text}\"" if text else "") + "]")
            rid = a["id"]
        self.table.touch(rid)
        self._publish("review_comments_changed")
        if note:
            self.announce(note)
        return True, f"added {c['id']}", c["id"]

    def _find(self, a: dict, cid: str) -> dict | None:
        return next((c for c in a["comments"] if c["id"] == cid), None)

    def comment_edit(self, cid: str, text: str) -> tuple[bool, str]:
        with self._lock:
            a = self._active
            if a is None:
                return False, "no review is open"
            c = self._find(a, cid)
            if c is None:
                return False, f"no comment {cid!r} in this review"
            text = (text or "").strip()[:review_comments.TEXT_MAX]
            if c["kind"] == "comment" and not text:
                return False, "a comment needs some text"
            c["text"] = text
            self._persist_comments(a)
            rid = a["id"]
        self.table.touch(rid)
        self._publish("review_comments_changed")
        return True, f"edited {cid}"

    def comment_delete(self, cid: str) -> tuple[bool, str]:
        with self._lock:
            a = self._active
            if a is None:
                return False, "no review is open"
            c = self._find(a, cid)
            if c is None:
                return False, f"no comment {cid!r} in this review"
            a["comments"].remove(c)
            self._persist_comments(a)
            rid = a["id"]
        self.table.touch(rid)
        self._publish("review_comments_changed")
        return True, f"deleted {cid}"

    def comment_mode_set(self, mode: str) -> tuple[bool, str]:
        if mode not in ("hold", "live"):
            return False, "comment mode is hold or live"
        with self._lock:
            a = self._active
            if a is None:
                return False, "no review is open"
            a["comment_mode"] = mode
            a["comments_asked"] = True      # answered — never ask after this
            rid = a["id"]
        self.table.touch(rid)
        self._publish("review_comments_changed")
        return True, ("holding — comments wait until the user says they're done"
                      if mode == "hold" else
                      "live — each comment will reach you as it's left")

    def comments_done(self) -> tuple[bool, str]:
        with self._lock:
            a = self._active
            if a is None:
                return False, "no review is open"
            n, m = self._open_counts(a)
            if n + m == 0:
                return False, "no open comments to go through"
            rid = a["id"]
        self.table.touch(rid)
        self.announce(f"[review {rid}: the user has finished commenting — "
                      f"{self._plural(n, 'comment')}, {self._plural(m, 'flag')}. "
                      f"Walk through them]")
        return True, f"{self._plural(n, 'comment')}, {self._plural(m, 'flag')}"

    def comments_status(self) -> tuple[bool, str]:
        with self._lock:
            if self._active is None:
                return False, "no review is open"
        return True, ""

    def comments_list(self) -> list[dict]:
        """Open comments in document order — the review's file order, then
        line — with flags after comments."""
        with self._lock:
            a = self._active
            if a is None:
                return []
            order = {f["path"]: i for i, f in enumerate(a["files"])}
            rows = [dict(c) for c in a["comments"] if c["status"] == "open"]
        rows.sort(key=lambda c: (c["kind"] == "flag", order.get(c["path"], 99),
                                 c["start"], c["id"]))
        return rows

    def comment_focus(self, cid: str) -> tuple[bool, str]:
        """Scroll the pad to a comment's span via the server-side selection.
        Marked as Ginu's own (`by`), so the marker never reports it back as
        something the user is pointing at."""
        with self._lock:
            a = self._active
            if a is None:
                return False, "no review is open"
            c = self._find(a, cid)
            if c is None:
                return False, f"no comment {cid!r} in this review"
            if not c.get("anchored", True):
                return True, (f"{cid} is unanchored — the file changed and "
                              f"its lines can't be trusted, so nothing to "
                              f"scroll to. The user's words: \"{c['text']}\"; it "
                              f"was on: \"{c['quote']}\"")
            a["selection"] = {"path": c["path"], "start_line": c["start"],
                              "end_line": c["end"], "by": "ginu"}
            rid = a["id"]
        self.table.touch(rid)
        self._publish()
        return True, f"focused {cid} at {c['path']}:{c['start']}–{c['end']}"

    def comment_discussed(self, cid: str) -> tuple[bool, str]:
        with self._lock:
            a = self._active
            if a is None:
                return False, "no review is open"
            c = self._find(a, cid)
            if c is None:
                return False, f"no comment {cid!r} in this review"
            c["status"] = "discussed"
            self._persist_comments(a)
            rid = a["id"]
        self.table.touch(rid)
        self._publish("review_comments_changed")
        return True, f"{cid} marked discussed"

    def marker(self) -> str:
        """The review facets of the per-turn marker: `review: 4 comments,
        1 flag held` and `pointing: <file>:N–M`. Counts only — the text rides
        the verb, never every turn."""
        with self._lock:
            a = self._active
            if a is None:
                return ""
            n, m = self._open_counts(a)
            mode = a["comment_mode"]
            sel = dict(a["selection"])
        parts = []
        if n + m:
            what = ", ".join(x for x in (
                self._plural(n, "comment") if n else "",
                self._plural(m, "flag") if m else "") if x)
            parts.append(f"review: {what}" + ("" if mode == "live" else " held"))
        if sel.get("path") and sel.get("by") != "ginu":
            parts.append(f"pointing: {sel['path']}:"
                         f"{sel['start_line']}–{sel['end_line']}")
        return " · ".join(parts)

    # -- expiry (R9) ----------------------------------------------------------

    def _expired(self, session_id: str, paths: list[str]) -> None:
        with self._lock:
            if self._active is not None and self._active["id"] == session_id:
                self._active = None
        self._publish("review_closed")
        self.announce("the review timed out — leases released, nothing "
                      "was decided")

    def _sweep_loop(self) -> None:
        import time as _t
        while True:
            _t.sleep(60)
            try:
                self.table.sweep()
            except Exception:
                pass
