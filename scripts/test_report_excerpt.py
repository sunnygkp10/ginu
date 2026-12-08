#!/usr/bin/env python3
"""The bug-report log collector's structural allow-list and time window.

Guards (backend identity and feedback design section 6.2):
  - the collector opens only session and machine day files;
  - a window crossing UTC midnight opens both days and keeps both halves;
  - incognito and empty windows return the exact disabled reasons.

Run:  python scripts/test_report_excerpt.py
"""
from __future__ import annotations

import builtins
import getpass
import json
import os
import pathlib
import socket
import sys
import tempfile
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG
from vori import report_excerpt
from vori.storage import machine, secrets, sessions

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(
        f"  {'ok' if ok else 'FAIL'}  {name}"
        + (f" — {detail}" if detail and not ok else "")
    )
    if not ok:
        FAILED += 1


def row(at: str, session: str, text: str) -> str:
    return json.dumps({"at": at, "session": session, "text": text})


def write_log(root: pathlib.Path, relative: str, *lines: str) -> None:
    path = root / "logs" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


def collect_with_open_trace(session_id: str, opened_at: datetime):
    opened: list[pathlib.Path] = []
    real_open = builtins.open

    def traced_open(file, *args, **kwargs):
        opened.append(pathlib.Path(file))
        return real_open(file, *args, **kwargs)

    builtins.open = traced_open
    try:
        result = report_excerpt.collect(session_id, opened_at=opened_at)
    finally:
        builtins.open = real_open
    return result, opened


def check_scrub() -> None:
    print("\nscrub")
    aws_id = "AKIAIOSFODNN7EXAMPLE"
    aws_secret = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    openai_key = "sk-proj-AbCdEfGhIjKlMnOpQrStUv"
    github_token = "ghp_ABCDEFGHIJKLMNOPQRSTuvwxyz012345"
    private_key = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "aB3dE5fG7hJ9kL2mN4pQ6rS8tU0vW1xY2zA4bC6dE8fG0hJ2kL4mN6pQ8rS0tU2v\n"
        "-----END RSA PRIVATE KEY-----"
    )
    bearer = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9."
        "eyJzdWIiOiIxMjM0NTY3ODkwIn0.signature"
    )
    email = "third.party@example.test"
    planted = [
        aws_id,
        aws_secret,
        openai_key,
        github_token,
        private_key,
        bearer,
        str(pathlib.Path.home()),
        getpass.getuser(),
        socket.gethostname(),
        f"{socket.gethostname()}.local",
        email,
    ]
    fixture = "\n".join(
        [
            f"home={pathlib.Path.home()}/notes by {getpass.getuser()}",
            f"hosts: {socket.gethostname()} {socket.gethostname()}.local",
            f"aws: {aws_id} {aws_secret}",
            openai_key,
            github_token,
            private_key,
            bearer,
            email,
        ]
    )
    result = report_excerpt.scrub(fixture)
    survivors = [value for value in planted if value and value in result]
    check("no planted private value survives", not survivors, str(survivors))
    check(
        "all scrub classes leave visible placeholders",
        all(
            placeholder in result
            for placeholder in ("~", "<user>", "<host>", "[redacted]", "<email>")
        ),
        result,
    )


def check_scrub_order() -> None:
    print("\npass order")
    fake_home = pathlib.Path("/Users/order-user")
    with (
        mock.patch.object(report_excerpt.Path, "home", return_value=fake_home),
        mock.patch.object(report_excerpt.getpass, "getuser", return_value="order-user"),
    ):
        result = report_excerpt.scrub("/Users/order-user/report.jsonl")
    check(
        "home replacement precedes username replacement",
        result == "~/report.jsonl",
        result,
    )


def check_entropy() -> None:
    print("\nexcerpt-only entropy")
    high_entropy = "aB3$dE5&fG7*hJ9!kL2@mN4#pQ6%"
    ordinary_word = "ordinaryordinaryordinaryword"
    positive = report_excerpt.scrub(f"value: {high_entropy}")
    negative = report_excerpt.scrub(f"value: {ordinary_word}")
    check(
        "high-entropy 28-character run is redacted",
        high_entropy not in positive and "<redacted:entropy>" in positive,
        positive,
    )
    check(
        "ordinary 28-character word is preserved",
        ordinary_word in negative,
        negative,
    )
    try:
        secrets.lint_content("ordinary-note.md", high_entropy)
        vault_lint_allows = True
    except secrets.SecretRefused:
        vault_lint_allows = False
    check(
        "excerpt entropy rule is unreachable from vault lint",
        vault_lint_allows,
    )


def check_preview_gate() -> None:
    print("\npreview and digest gate")
    collection = report_excerpt.ExcerptCollection(
        lines=(
            row("2026-09-17T00:01:00Z", "current", "first line"),
            row("2026-09-17T00:02:00Z", "current", "remove this line"),
            row("2026-09-17T00:03:00Z", "current", "last line"),
        )
    )
    with mock.patch.object(report_excerpt, "collect", return_value=collection):
        preview = report_excerpt.build_preview("current")

    original_confirmation = preview.confirm()
    original_send = report_excerpt.send_confirmed_excerpt(original_confirmation)
    rendered_preview = ("\n".join(preview.lines) + "\n").encode("utf-8")
    check(
        "uploaded body is byte-for-byte the preview body",
        original_send.sent
        and original_send.uploaded_body == rendered_preview
        and original_send.uploaded_body == original_confirmation.body,
        repr(original_send),
    )

    removed = preview.remove_line(2)
    edited_confirmation = preview.confirm()
    edited_send = report_excerpt.send_confirmed_excerpt(edited_confirmation)
    check(
        "removing a preview line removes it from upload and changes digest",
        removed in original_confirmation.body.decode("utf-8")
        and removed not in edited_send.uploaded_body.decode("utf-8")
        and edited_confirmation.digest != original_confirmation.digest,
        repr(edited_send),
    )

    mutated = replace(
        edited_confirmation,
        body=edited_confirmation.body + b"mutation after confirm\n",
    )
    refused = report_excerpt.send_confirmed_excerpt(mutated)
    check(
        "mutated buffer is rejected and preview reopens",
        not refused.sent
        and refused.uploaded_body is None
        and refused.reopen_preview
        and refused.reason == report_excerpt.DIGEST_MISMATCH_REASON,
        repr(refused),
    )


def check_preview_is_scrubbed() -> None:
    """The scrub must be on the collect -> upload path, not merely importable.

    Without this, deleting the `scrub()` call from `build_preview` leaves every
    other assertion here green while a planted secret reaches the upload bytes
    — which is the one failure this whole module exists to prevent.
    """
    print("\nthe path from collect to upload is scrubbed")
    token = "ghp_ABCDEFGHIJKLMNOPQRSTuvwxyz012345"
    collection = report_excerpt.ExcerptCollection(
        lines=(
            row("2026-09-17T00:01:00Z", "current", f"token {token}"),
            row("2026-09-17T00:02:00Z", "current", f"home {pathlib.Path.home()}"),
        )
    )
    with mock.patch.object(report_excerpt, "collect", return_value=collection):
        preview = report_excerpt.build_preview("current")
    uploaded = report_excerpt.send_confirmed_excerpt(preview.confirm())
    body = uploaded.uploaded_body.decode("utf-8")
    check(
        "a planted secret never reaches the confirmed upload bytes",
        token not in body and str(pathlib.Path.home()) not in body,
        body,
    )


def check_excerpt_cap() -> None:
    print("\nfinal scrubbed excerpt cap")
    expected_cap = 200 * 1024
    check(
        "cap is exactly 200 times 1024 bytes",
        report_excerpt.MAX_EXCERPT_BYTES == expected_cap,
        str(report_excerpt.MAX_EXCERPT_BYTES),
    )

    just_under = report_excerpt.ExcerptPreview(lines=["u" * (expected_cap - 2)])
    under_confirmation = just_under.confirm()
    under_send = report_excerpt.send_confirmed_excerpt(under_confirmation)
    check(
        "a final buffer just under the cap confirms normally",
        under_send.sent
        and under_send.uploaded_body == under_confirmation.body
        and under_confirmation.excerpt_lines == 1
        and under_confirmation.excerpt_bytes == expected_cap - 1
        and under_send.excerpt_lines == under_confirmation.excerpt_lines
        and under_send.excerpt_bytes == under_confirmation.excerpt_bytes,
        repr(under_send),
    )

    over_preview = report_excerpt.ExcerptPreview(lines=["o" * 89] * 2_314)
    over_body = ("\n".join(over_preview.lines) + "\n").encode("utf-8")
    refusal = None
    over_confirmation = None
    try:
        over_confirmation = over_preview.confirm()
    except report_excerpt.ExcerptTooLarge as error:
        refusal = error
    check(
        "an over-cap buffer refuses with exact final counts",
        refusal is not None
        and refusal.excerpt_lines == 2_314
        and refusal.excerpt_bytes == len(over_body)
        and str(refusal)
        == "This excerpt is 2,314 lines and 204 KB. The limit is 200 KB."
        and refusal.actions
        == ("Use the last 10 minutes instead", "Remove lines"),
        repr(refusal),
    )
    check(
        "refusal never creates or uploads a truncated body",
        over_confirmation is None
        and refusal is not None
        and refusal.uploaded_body is None,
        "a confirmation body was created"
        if over_confirmation is not None
        else repr(refusal),
    )

    removable = report_excerpt.ExcerptPreview(
        lines=["a" * (expected_cap // 2), "b" * (expected_cap // 2)]
    )
    refused_before_removal = False
    try:
        removable.confirm()
    except report_excerpt.ExcerptTooLarge:
        refused_before_removal = True
    removable.remove_line(2)
    after_removal = removable.confirm()
    check(
        "removing lines can take the final buffer under the cap",
        refused_before_removal
        and after_removal.excerpt_lines == 1
        and after_removal.excerpt_bytes == expected_cap // 2 + 1,
        (
            f"refused_before={refused_before_removal}, "
            f"lines={after_removal.excerpt_lines}, "
            f"bytes={after_removal.excerpt_bytes}"
        ),
    )

    high_entropy = (
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        * ((expected_cap // 62) + 1)
    )[:expected_cap]
    collection = report_excerpt.ExcerptCollection(
        lines=(row("2026-09-17T00:01:00Z", "current", high_entropy),)
    )
    collected_body = ("\n".join(collection.lines) + "\n").encode("utf-8")
    scrubbed_confirmation = None
    premature_refusal = None
    try:
        with mock.patch.object(report_excerpt, "collect", return_value=collection):
            scrubbed_preview = report_excerpt.build_preview("current")
        scrubbed_confirmation = scrubbed_preview.confirm()
    except report_excerpt.ExcerptTooLarge as error:
        premature_refusal = error
    check(
        "cap measurement happens after scrub and line removals",
        len(collected_body) > expected_cap
        and premature_refusal is None
        and scrubbed_confirmation is not None
        and scrubbed_confirmation.excerpt_bytes < expected_cap
        and scrubbed_confirmation.excerpt_bytes
        == len(scrubbed_confirmation.body)
        and high_entropy.encode("utf-8") not in scrubbed_confirmation.body
        and b"redacted" in scrubbed_confirmation.body,
        repr(premature_refusal or scrubbed_confirmation),
    )


def check_narrowing_path() -> None:
    print("\n10-minute narrowing path")
    opened_at = datetime(2026, 9, 17, 12, 0, tzinfo=timezone.utc)
    windows: list[timedelta] = []

    def collect_for_window(session_id, *, opened_at, window):
        windows.append(window)
        label = "ten minutes" if window == timedelta(minutes=10) else "thirty minutes"
        return report_excerpt.ExcerptCollection(
            lines=(row("2026-09-17T11:59:00Z", session_id, label),)
        )

    with mock.patch.object(report_excerpt, "collect", side_effect=collect_for_window):
        preview = report_excerpt.build_preview("current", opened_at=opened_at)
        narrowed = preview.use_last_10_minutes()
    check(
        "narrowing recollects, scrubs, and previews against the same open time",
        windows == [timedelta(minutes=30), timedelta(minutes=10)]
        and "thirty minutes" in preview.lines[0]
        and "ten minutes" in narrowed.lines[0],
        f"windows={windows!r}, narrowed={narrowed.lines!r}",
    )


def main() -> int:
    original_incognito = CFG.INCOGNITO
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        root = pathlib.Path(tmp)
        CFG.INCOGNITO = False

        print("UTC-midnight window")
        opened_at = datetime(2026, 9, 17, 0, 10, tzinfo=timezone.utc)
        yesterday_session = sessions.path_for(
            datetime(2026, 9, 16, tzinfo=timezone.utc)
        )
        yesterday_machine = machine.path_for(
            datetime(2026, 9, 16, tzinfo=timezone.utc)
        )
        today_session = sessions.path_for(opened_at)
        today_machine = machine.path_for(opened_at)
        write_log(
            root,
            yesterday_session,
            row("2026-09-16T23:30:00Z", "current", "too old"),
            row("2026-09-16T23:45:00Z", "current", "before midnight"),
            row("2026-09-16T23:50:00Z", "other", "another session"),
        )
        write_log(
            root,
            yesterday_machine,
            row("2026-09-16T23:55:00Z", "current", "machine before"),
        )
        write_log(
            root,
            today_session,
            row("2026-09-17T00:05:00Z", "current", "after midnight"),
        )
        write_log(
            root,
            today_machine,
            row("2026-09-17T00:11:00Z", "current", "after report open"),
            row("2026-09-17T00:08:00Z", "current", "machine after"),
        )

        result, opened = collect_with_open_trace("current", opened_at)
        texts = [json.loads(line)["text"] for line in result.lines]
        check(
            "both UTC days contribute eligible lines",
            texts
            == [
                "before midnight",
                "machine before",
                "after midnight",
                "machine after",
            ],
            str(texts),
        )
        expected = {
            root / "logs" / yesterday_session,
            root / "logs" / yesterday_machine,
            root / "logs" / today_session,
            root / "logs" / today_machine,
        }
        check(
            "only both allow-listed day files are opened",
            set(opened) == expected and len(opened) == len(expected),
            str(opened),
        )

        print("\nordinary window allow-list")
        noon = datetime(2026, 9, 17, 12, 0, tzinfo=timezone.utc)
        result, opened = collect_with_open_trace("current", noon)
        expected = {
            root / "logs" / sessions.path_for(noon),
            root / "logs" / machine.path_for(noon),
        }
        check(
            "exactly the two helper-selected files are opened",
            set(opened) == expected and len(opened) == 2,
            str(opened),
        )
        check(
            "no eligible lines disables the control with exact reason",
            result.disabled
            and result.reason == "Nothing has been written in the last 30 minutes.",
            result.reason,
        )

        print("\nincognito")
        CFG.INCOGNITO = True
        result, opened = collect_with_open_trace("current", noon)
        check(
            "incognito disables with exact reason",
            result.disabled
            and result.reason
            == "This session is incognito, so nothing was written down to attach.",
            result.reason,
        )
        check("incognito opens no files", opened == [], str(opened))

        check_scrub()
        check_scrub_order()
        check_entropy()
        check_preview_gate()
        check_preview_is_scrubbed()
        check_excerpt_cap()
        check_narrowing_path()

    CFG.INCOGNITO = original_incognito
    os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
