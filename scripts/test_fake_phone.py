#!/usr/bin/env python3
"""Does the fake phone actually speak WebRTC, and does the fake server's
one-session rule hold against it?

remote-build-plan.md remote/12: this is also the proof, on this machine,
that aiortc (decision 2) installs and gathers a real connection before
remote/13+ depends on it — if `import aiortc` or ICE gathering were broken,
every test below would fail at the first `await`.

    uv run scripts/test_fake_phone.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import aiortc  # noqa: E402

from fake_phone import AnswerTimeout, FakePhone, PhoneRefused  # noqa: E402
from fake_remote_server import FakeServer  # noqa: E402

from vori.remote.client import RemoteClient  # noqa: E402

FAILS: list[str] = []
TOTAL = 0


def check(ok: bool, label: str) -> None:
    global TOTAL
    TOTAL += 1
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


def test_second_phone_refused() -> None:
    print(f"\n\033[1maiortc {aiortc.__version__} — two fake phones cannot exist\033[0m\n")
    SECRET = "test-secret-phone"
    with FakeServer(secret=SECRET).start() as srv:
        mac = RemoteClient(srv.base_url, SECRET)
        err = mac.open_session("tok-1", "048213", 1800)
        check(err is None, f"the Mac opens a session (got {err!r})")

        phone1 = FakePhone(srv.base_url)
        result = phone1.pair("tok-1", "048213")
        check(bool(result.credential), "the first phone pairs and gets a credential")

        phone2 = FakePhone(srv.base_url)
        try:
            phone2.pair("tok-1", "048213")
            check(False, "a second phone pairing the same token should be refused")
        except PhoneRefused as e:
            check(
                str(e) == "This link is no longer valid.",
                f"the second phone gets the byte-identical bland refusal (got {e!r})",
            )

        mac.end_session()


def test_wrong_passcode_refused() -> None:
    print("\n\033[1mwrong passcode is the same bland refusal\033[0m\n")
    SECRET = "test-secret-phone-2"
    with FakeServer(secret=SECRET).start() as srv:
        mac = RemoteClient(srv.base_url, SECRET)
        mac.open_session("tok-2", "111111", 1800)

        phone = FakePhone(srv.base_url)
        try:
            phone.pair("tok-2", "000000")
            check(False, "a wrong passcode should be refused")
        except PhoneRefused as e:
            check(
                str(e) == "This link is no longer valid.",
                f"wrong passcode gets the bland refusal (got {e!r})",
            )

        mac.end_session()


def test_offer_is_non_trickle_and_well_formed() -> None:
    print("\n\033[1ma fake phone gathers and posts one complete non-trickle offer\033[0m\n")
    SECRET = "test-secret-phone-3"
    with FakeServer(secret=SECRET).start() as srv:
        mac = RemoteClient(srv.base_url, SECRET)
        mac.open_session("tok-3", "048213", 1800)

        phone = FakePhone(srv.base_url)
        phone.pair("tok-3", "048213")

        async def gather() -> tuple[str, str]:
            sdp = await phone.gather_offer()
            state = phone.ice_gathering_state
            await phone.close()
            return sdp, state

        sdp, gathering_state = asyncio.run(gather())

        check(gathering_state == "complete", f"gathering finished before the offer was read (got {gathering_state!r})")
        check(sdp.startswith("v=0"), "the SDP looks like an SDP")
        check("a=candidate" in sdp, "the offer already carries gathered ICE candidates — nothing to trickle")
        check("application" in sdp, "the data channel's m-line is in the offer")

        phone.post_offer(sdp)
        polled = mac.poll_offer()
        check(
            polled == (sdp, None, None, None),
            "the Mac polls exactly the SDP the phone posted, with no TURN configured locally",
        )
        polled_again = mac.poll_offer()
        check(
            polled_again == (None, None, None, None),
            "the offer was consumed by the first poll",
        )

        mac.end_session()


def test_answer_poll_gives_up() -> None:
    print("\n\033[1mpolling for an answer that never arrives gives up, doesn't hang\033[0m\n")
    SECRET = "test-secret-phone-4"
    with FakeServer(secret=SECRET).start() as srv:
        mac = RemoteClient(srv.base_url, SECRET)
        mac.open_session("tok-4", "048213", 1800)

        phone = FakePhone(srv.base_url)
        phone.pair("tok-4", "048213")

        try:
            phone.poll_answer(interval_s=0.05, giveup_s=0.2)
            check(False, "no answer was ever posted — poll_answer should time out")
        except AnswerTimeout:
            check(True, "poll_answer raises AnswerTimeout instead of hanging")

        mac.end_session()


def main() -> int:
    test_second_phone_refused()
    test_wrong_passcode_refused()
    test_offer_is_non_trickle_and_well_formed()
    test_answer_poll_gives_up()

    print(
        f"\n  {TOTAL - len(FAILS)}/{TOTAL} passed"
        + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "")
        + "\n"
    )
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
