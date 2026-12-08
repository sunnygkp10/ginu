"""The service-notice parser (service-notice plan, task 1). No I/O.

    python scripts/test_notices_parse.py
"""

from __future__ import annotations

import json
import pathlib
import sys
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.notices import parse as P  # noqa: E402

NOW = datetime(2026, 10, 6, 12, 0, 0, tzinfo=timezone.utc)


def n(**kw):
    base = {"id": "a", "severity": "info", "title": "T", "body": "B",
            "starts": "2026-10-06T00:00:00Z", "ends": "2026-10-07T00:00:00Z"}
    base.update(kw)
    return base


def doc(*notices, schema=1):
    return json.dumps({"schema": schema, "notices": list(notices)})


def ids(text, now=NOW):
    return [x["id"] for x in P.parse_notices(text, now)]


def refused(text):
    try:
        P.parse_notices(text, NOW)
    except P.NoticeFileInvalid:
        return True
    return False


def t(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def test_a_live_notice_parses():
    [got] = P.parse_notices(doc(n(url="https://ginu.ai/status")), NOW)
    assert got == {"id": "a", "severity": "info", "title": "T", "body": "B",
                   "starts": "2026-10-06T00:00:00Z",
                   "ends": "2026-10-07T00:00:00Z",
                   "url": "https://ginu.ai/status"}


def test_unreadable_document_is_a_failed_fetch():
    for text in ["not json", "[]", "null", '"x"',
                 json.dumps({"notices": []}), doc(schema=2), doc(schema="1"),
                 json.dumps({"schema": 1, "notices": "x"})]:
        assert refused(text), text


def test_over_32kb_is_a_failed_fetch():
    assert refused(doc(n(body="x" * 40_000)))


def test_empty_list_is_valid_and_empty():
    assert P.parse_notices(doc(), NOW) == []


def test_missing_or_blank_required_field_drops_the_notice():
    for field in ["id", "title", "starts", "ends"]:
        bad = n()
        del bad[field]
        assert ids(doc(bad, n(id="ok"))) == ["ok"], field
        assert ids(doc(n(**{field: "  "}), n(id="ok"))) == ["ok"], field


def test_unparseable_or_zoneless_times_drop_the_notice():
    for value in ["tomorrow", "2026-13-40T00:00:00Z", 5, None,
                  "2026-10-06T00:00:00"]:
        assert ids(doc(n(starts=value), n(id="ok"))) == ["ok"], value
        assert ids(doc(n(ends=value), n(id="ok"))) == ["ok"], value


def test_ends_must_be_after_starts():
    same = "2026-10-06T10:00:00Z"
    assert ids(doc(n(starts=same, ends=same))) == []
    assert ids(doc(n(starts="2026-10-06T11:00:00Z",
                     ends="2026-10-06T10:00:00Z"))) == []


def test_clock_edges():
    d = doc(n(starts="2026-10-06T10:00:00Z", ends="2026-10-06T11:00:00Z"))
    assert ids(d, t("2026-10-06T09:59:59Z")) == []          # before starts
    assert ids(d, t("2026-10-06T10:00:00Z")) == ["a"]       # exactly starts
    assert ids(d, t("2026-10-06T10:59:59Z")) == ["a"]
    assert ids(d, t("2026-10-06T11:00:00Z")) == []          # exactly ends: gone


def test_offsets_are_honoured():
    d = doc(n(starts="2026-10-06T10:00:00+02:00",
              ends="2026-10-06T11:00:00+02:00"))
    assert ids(d, datetime(2026, 10, 6, 8, 30, tzinfo=timezone.utc)) == ["a"]
    assert ids(d, datetime(2026, 10, 6, 10, 30, tzinfo=timezone.utc)) == []


def test_a_naive_now_is_read_as_utc():
    assert ids(doc(n()), datetime(2026, 10, 6, 12, 0, 0)) == ["a"]


def test_unknown_severity_degrades_to_info():
    for given, want in [("catastrophe", "info"), (None, "info"),
                        ("outage", "outage"), ("warning", "warning"),
                        ("info", "info")]:
        [got] = P.parse_notices(doc(n(severity=given)), NOW)
        assert got["severity"] == want, given


def test_text_is_capped_not_rejected():
    [got] = P.parse_notices(doc(n(title="t" * 200, body="b" * 900)), NOW)
    assert len(got["title"]) == P.TITLE_MAX == 80
    assert len(got["body"]) == P.BODY_MAX == 280


def test_text_is_kept_literal():
    [got] = P.parse_notices(doc(n(body="<b>bold</b> **x**")), NOW)
    assert got["body"] == "<b>bold</b> **x**"


def test_missing_body_is_empty():
    bad = n()
    del bad["body"]
    [got] = P.parse_notices(doc(bad), NOW)
    assert got["body"] == ""


def test_non_https_url_is_dropped_but_the_notice_stays():
    for url in ["http://ginu.ai/s", "javascript:alert(1)", "ftp://x/y",
                "//ginu.ai/s", "ginu.ai/s", 5, "", "https://"]:
        [got] = P.parse_notices(doc(n(url=url)), NOW)
        assert "url" not in got, url


def test_at_most_three_soonest_ends_first():
    d = doc(n(id="e", ends="2026-10-09T00:00:00Z"),
            n(id="b", ends="2026-10-07T00:00:00Z"),
            n(id="d", ends="2026-10-08T12:00:00Z"),
            n(id="a", ends="2026-10-06T13:00:00Z"),
            n(id="c", ends="2026-10-08T00:00:00Z"))
    assert ids(d) == ["a", "b", "c"]


def test_duplicate_ids_keep_the_first():
    [got] = P.parse_notices(doc(n(title="one"), n(title="two")), NOW)
    assert got["title"] == "one"


def test_non_object_entries_are_skipped():
    assert ids(doc("x", 3, None, n(id="ok"))) == ["ok"]


def main() -> int:
    fails = 0
    tests = [(k, v) for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        try:
            fn()
            print(f"  \033[32m✓\033[0m {name}")
        except Exception as e:  # noqa: BLE001
            fails += 1
            print(f"  \033[31m✗\033[0m {name}: {e!r}")
    print(f"\n  {len(tests) - fails}/{len(tests)} passed\n")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
