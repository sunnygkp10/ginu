#!/usr/bin/env python3
"""Measure the addressing classifier on real transcripts — BEFORE arming it.

The spec's own test plan (§11.6): replay real room transcripts through the
classifier offline and measure
addressed/not-addressed accuracy before wiring it in. This is that tool.
CFG.ADDRESSING stays off until the numbers this prints are believable.

Input formats, chosen for what actually exists on this machine:

  --text "utterance"        one utterance, judged with an empty window
  --file lines.txt          plain lines; each judged with the lines above it
                            as the rolling window (labelled "you:"/"vori:"
                            prefixes are respected, bare lines become "you:")
  --labelled cases.jsonl    one JSON object per line:
                              {"text": ..., "window": [...], "addressed":
                               true|false, "kind": "chat"|"work"}
                            prints accuracy against the labels — this is
                            the §11.6 number.

The first run downloads the model weights (~400MB) if they are not cached.

Run:  .venv/bin/python scripts/eval_addressing.py --text "how's it going"
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import addressing  # noqa: E402


def judge(clf, window, text) -> tuple:
    t0 = time.monotonic()
    verdict = clf.judge(window, text)
    ms = (time.monotonic() - t0) * 1000
    return verdict, ms


def show(text, verdict, ms, window_n) -> None:
    if verdict is None:
        line = "ABSTAIN (model unavailable or reply unparseable)"
    else:
        line = (f"{'addressed' if verdict.addressed else 'NOT addressed':13s}"
                f"  {verdict.kind:4s}")
    print(f"  {line}  {ms:7.0f}ms  ctx={window_n}  {text[:70]!r}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--text")
    ap.add_argument("--file")
    ap.add_argument("--labelled")
    ap.add_argument("--model", default=None,
                    help="override CFG.CLASSIFIER_MODEL")
    args = ap.parse_args()
    if not (args.text or args.file or args.labelled):
        ap.error("one of --text, --file, --labelled is required")

    clf = addressing.Classifier(model=args.model)
    print("loading the classifier (first run downloads the weights)...")
    t0 = time.monotonic()
    clf._load()
    if clf._failed:
        print("the model failed to load — nothing can be measured")
        return 1
    print(f"loaded in {time.monotonic() - t0:.1f}s\n")

    if args.text:
        verdict, ms = judge(clf, [], args.text)
        show(args.text, verdict, ms, 0)
        return 0

    if args.file:
        window: list[str] = []
        for raw in open(args.file):
            raw = raw.strip()
            if not raw:
                continue
            who, _, rest = raw.partition(":")
            if _ and who.strip().lower() in ("you", "vori", "room"):
                text = rest.strip()
                label = who.strip().lower()
            else:
                text, label = raw, "you"
            verdict, ms = judge(clf, window[-8:], text)
            show(text, verdict, ms, len(window[-8:]))
            window.append(f"{label}: {text}")
        return 0

    # labelled: the accuracy number the spec asks for
    total = hits = kind_hits = kind_total = abstains = 0
    for raw in open(args.labelled):
        raw = raw.strip()
        if not raw:
            continue
        case = json.loads(raw)
        verdict, ms = judge(clf, case.get("window", []), case["text"])
        show(case["text"], verdict, ms, len(case.get("window", [])))
        total += 1
        if verdict is None:
            abstains += 1
            continue
        want = bool(case["addressed"])
        if verdict.addressed == want:
            hits += 1
        else:
            print(f"        ^ WRONG — labelled "
                  f"{'addressed' if want else 'not addressed'}")
        if "kind" in case and want:
            kind_total += 1
            if verdict.kind == case["kind"]:
                kind_hits += 1
    print(f"\n  addressed accuracy: {hits}/{total - abstains}"
          f"{f'  ({abstains} abstained)' if abstains else ''}")
    if kind_total:
        print(f"  kind accuracy (on addressed): {kind_hits}/{kind_total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
