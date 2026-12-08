"""Serving a stored page (htmlpad design §10.4, task 1.7).

The desk route returns the fragment as text that runs nothing when opened
directly, and nothing but a well-formed id/version reaches the store. The
phone's query returns the same fragment as numbered chunks that
`parts.split_reply` can split, and a 200 KB page comes back whole after
being split into wire parts and reassembled.

Run:  python scripts/test_page_serve.py
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori.pages import check, serve, store  # noqa: E402

FIXTURE = ROOT / "scripts" / "fixtures" / "pages" / "review.html"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = self.tmp.name
        self.fragment = FIXTURE.read_text(encoding="utf-8")
        _, man = check.validate(self.fragment)
        self.pid = store.save(self.fragment, man)

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = self._old
        self.tmp.cleanup()


class RouteTests(Base):
    def setUp(self) -> None:
        super().setUp()
        from vori.config import CFG
        CFG.STATE_STORE = True
        from vori.state import runtime
        from vori.state.relay import Relay
        from vori.state.server import StateServer
        runtime.reset()
        rt = runtime.get()
        web = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, web, True)
        Path(web, "index.html").write_text("<title>v</title>")
        self.srv = StateServer(rt, Relay(rt), port=0, web_root=web)
        self.addCleanup(self.srv.stop)

    def get(self, path, headers=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        c.putrequest("GET", path, skip_host=True, skip_accept_encoding=True)
        c.putheader("Host", host or f"127.0.0.1:{self.srv.port}")
        for k, v in (headers or {}).items():
            c.putheader(k, v)
        c.endheaders()
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, dict(r.getheaders()), body

    def test_good_id_is_text_that_runs_nothing(self) -> None:
        status, hdr, body = self.get(f"/page/{self.pid}/1")
        self.assertEqual(status, 200)
        self.assertEqual(body.decode("utf-8"), self.fragment)
        self.assertEqual(hdr["Content-Type"], "text/plain; charset=utf-8")
        self.assertEqual(hdr["X-Content-Type-Options"], "nosniff")
        self.assertTrue(hdr["Content-Security-Policy"].startswith("default-src 'none'; sandbox"))

    def test_bad_ids_404(self) -> None:
        (Path(self.tmp.name) / "secret.txt").write_text("root:x")
        for path in (f"/page/{self.pid}", f"/page/{self.pid}/", f"/page/{self.pid}/2",
                     f"/page/{self.pid}/0", f"/page/{self.pid}/01", f"/page/{self.pid}/1/",
                     f"/page/{self.pid}/1.html", f"/page/{self.pid}/../../secret.txt",
                     "/page/../secret.txt", "/page/%2e%2e/secret.txt", "/page/p-00000000/1",
                     f"/page/{self.pid.upper()}/1", "/page/", "/page//etc/passwd"):
            with self.subTest(path=path):
                status, _h, body = self.get(path)
                self.assertIn(status, (403, 404))
                self.assertNotIn(b"root:", body)
                self.assertNotIn(b"<article", body)

    def test_is_host_and_origin_gated(self) -> None:
        url = f"/page/{self.pid}/1"
        self.assertEqual(self.get(url, host="evil.example")[0], 403)
        self.assertEqual(self.get(url, {"Origin": "http://evil.example"})[0], 403)


class QueryTests(Base):
    def test_query_chunks_and_refuses_unknown(self) -> None:
        from vori.state.registry import HandlerError, Registry
        reg = Registry()
        serve.register(reg)
        out = reg.run_query("page.html", {"id": self.pid, "version": 1})
        self.assertEqual("".join(out[str(i)] for i in range(out["n"])), self.fragment)
        for bad in ({"id": "../x"}, {"id": "p-00000000"}, {"id": self.pid, "version": 2}):
            with self.subTest(bad=bad):
                with self.assertRaises(HandlerError) as e:
                    reg.run_query("page.html", bad)
                self.assertEqual(e.exception.code, "not_found")

    def test_200k_page_survives_the_wire_split(self) -> None:
        from vori.state import parts
        from vori.state.registry import Registry
        filler = "".join(f"<p>line {i} — é ✓ \"quoted\" &amp; " + "more text " * 9 + "</p>\n"
                         for i in range(1900))
        big = self.fragment.replace("</article>", f"<section id=\"bulk\" data-label=\"Bulk\">{filler}</section></article>")
        self.assertGreater(len(big.encode("utf-8")), 200 * 1024)
        refusals, man = check.validate(big)
        self.assertEqual(refusals, [])
        pid = store.save(big, man)
        reg = Registry()
        serve.register(reg)
        data = reg.run_query("page.html", {"id": pid, "version": 1})
        frames = parts.split_reply({"t": "result", "id": 7, "ok": True, "data": data})
        self.assertGreater(len(frames), 20)
        for f in frames:                          # every wire part fits
            self.assertLessEqual(len(json.dumps(f)), parts.PART_MAX + 1024)
        merged: dict = {}
        for f in frames:
            merged.update(f["data"])
        self.assertEqual("".join(merged[str(i)] for i in range(merged["n"])), big)


if __name__ == "__main__":
    unittest.main()
