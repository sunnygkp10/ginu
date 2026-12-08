"""What the model is doing to your files, in a shape the conversation can print.

The CLI already sends all of this and the bridge used to throw it away. An
`Edit` result carries a `structuredPatch` — a unified diff hunk, prefixes and
all — so nothing here has to *compute* a diff. It only has to decide what is
worth showing and how much of it.

Deliberately not a general tool-result parser. It knows the handful of shapes
that touch files and stays silent about everything else — this prints into the
conversation, and something that tried to render every tool would bury it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass
class Entry:
    """One thing that happened to one file."""

    tool: str
    path: str = ""
    added: int = 0
    removed: int = 0
    lines: int = 0                       # for reads, which change nothing
    hunks: list[list[str]] = field(default_factory=list)
    # Each hunk's `newStart` — the line of the file the hunk begins at. The
    # patch always carried it; it used to be dropped, which left a link to
    # the edit with nowhere to land (VS Code design §1, T13).
    starts: list[int] = field(default_factory=list)
    note: str = ""

    @property
    def line(self) -> int:
        """Where to open the file for this entry: the first hunk's start, 0
        when there is none (a read, or a write with no patch)."""
        return self.starts[0] if self.starts else 0

    @property
    def short(self) -> str:
        """Repo-relative where possible. An absolute path is mostly prefix."""
        if not self.path:
            return self.note or self.tool
        try:
            rel = os.path.relpath(self.path, os.getcwd())
        except ValueError:                       # different drive on Windows
            rel = self.path
        # A path that climbs out of the project is worse than the absolute one.
        return self.path if rel.startswith("..") else rel

    @property
    def counts(self) -> str:
        if self.added or self.removed:
            return f"+{self.added} −{self.removed}"
        if self.lines:
            return f"{self.lines} lines"
        return ""

    def diff(self) -> list[tuple[str, str]]:
        """The hunk as (style-class, text) pairs, ready to draw."""
        out: list[tuple[str, str]] = []
        for hunk in self.hunks:
            for line in hunk:
                if line.startswith("+"):
                    out.append(("diff.add", line))
                elif line.startswith("-"):
                    out.append(("diff.remove", line))
                else:
                    out.append(("system", line))
        return out


def summarise(result: dict) -> Entry | None:
    """Turn one `tool_use_result` payload into an entry, or None if it isn't
    about a file.

    Shapes confirmed against the running CLI rather than assumed:

      Edit   → filePath, oldString, newString, structuredPatch[], userModified
      Read   → {type: "text", file: {filePath, content, numLines}}
      Write  → filePath, plus content or a patch

    Anything else falls through to None and nothing is printed about it.
    """
    if not isinstance(result, dict):
        return None

    # Read: nested under `file`, and changes nothing.
    if "file" in result and isinstance(result["file"], dict):
        f = result["file"]
        return Entry(
            tool="read",
            path=f.get("filePath", ""),
            lines=int(f.get("numLines") or 0),
        )

    path = result.get("filePath")
    if not path:
        return None

    patch = result.get("structuredPatch") or []
    added = removed = 0
    hunks: list[list[str]] = []
    starts: list[int] = []
    for hunk in patch:
        lines = hunk.get("lines") or []
        hunks.append(lines)
        try:
            starts.append(max(0, int(hunk.get("newStart") or 0)))
        except (TypeError, ValueError):
            starts.append(0)
        added += sum(1 for l in lines if l.startswith("+"))
        removed += sum(1 for l in lines if l.startswith("-"))

    # A Write with no patch is a new file: everything in it is an addition.
    if not patch and result.get("content"):
        added = len(str(result["content"]).splitlines())

    entry = Entry(
        tool="edit" if patch else "write",
        path=path,
        added=added,
        removed=removed,
        hunks=hunks,
        starts=starts,
    )
    if result.get("userModified"):
        entry.note = "you edited this too"
    return entry
