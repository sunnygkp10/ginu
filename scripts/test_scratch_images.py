"""The scratchpad image store and everything that serves it.

The point of the `image` component is that vori can put pixels on the
user's screen — phone included — WITHOUT the web server becoming a reader of
arbitrary files. These tests pin the three halves of that: paths are copied
into a vori-owned store (and only ids come out), the serving routes cannot
be talked into leaving the store, and non-images (SVG included) never get in.

Run:  python scripts/test_scratch_images.py
"""
from __future__ import annotations

import base64
import http.client
import os
import shutil
import struct
import time
import sys
import tempfile
import unittest
import zlib
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from vori import scratch_images as si  # noqa: E402


def _chunk(kind: bytes, body: bytes) -> bytes:
    crc = zlib.crc32(kind + body) & 0xFFFFFFFF
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)


def make_png(w: int = 8, h: int = 6, noise: bool = False) -> bytes:
    if noise:
        import numpy as np
        rows = np.random.default_rng(1).integers(0, 256, (h, w * 3), dtype="uint8")
        raw = b"".join(b"\x00" + rows[y].tobytes() for y in range(h))
    else:
        raw = b"".join(b"\x00" + b"\x10\x80\xf0" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b""))



class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ, {"VORI_HOME": str(self.tmp / "home")})
        p.start()
        self.addCleanup(p.stop)
        self.home = self.tmp / "home"
        self.png = self.tmp / "shot.png"
        self.png.write_bytes(make_png(8, 6))


class StoreTests(Base):
    def test_push_copies_into_the_store_and_references_ids_only(self):
        out = si.resolve({"type": "image", "images": [
            {"path": str(self.png), "caption": "the login page"}]})
        img = out["images"][0]
        self.assertTrue(si.ID_RE.match(img["id"]))
        self.assertEqual(
            (self.home / "scratch-images" / f"{img['id']}.png").read_bytes(),
            self.png.read_bytes())
        self.assertEqual((img["w"], img["h"]), (8, 6))
        # the component the browser gets names ids: no path in any
        # structured field
        structured = {k: v for k, v in out.items() if k != "text"}
        self.assertNotIn(str(self.png), repr(structured))
        # ...while the stub's raw source is the paths and captions
        self.assertIn(str(self.png), out["text"])
        self.assertIn("the login page", out["text"])
        # and the copy is independent of the original
        self.png.unlink()
        mime, data = si.read(img["id"], "full")
        self.assertEqual(mime, "image/png")
        self.assertEqual(data[:4], b"\x89PNG")

    def test_same_bytes_share_one_id(self):
        twin = self.tmp / "other-name.png"
        shutil.copy(self.png, twin)
        a = si.store_file(str(self.png))
        b = si.store_file(str(twin))
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(len(list(si.store_dir().iterdir())), 1)

    def test_layouts_and_counts(self):
        one = {"path": str(self.png)}
        self.assertEqual(si.resolve({"images": [one]})["layout"], "single")
        self.assertEqual(si.resolve({"images": [one] * 3})["layout"], "grid")
        cmp_ = si.resolve({"layout": "compare", "images": [one, one]})
        self.assertEqual([i["label"] for i in cmp_["images"]],
                         ["before", "after"])
        for bad in ({"layout": "compare", "images": [one]},
                    {"layout": "single", "images": [one, one]},
                    {"layout": "mosaic", "images": [one]},
                    {"images": []}, {},
                    {"images": [one] * (si.MAX_IMAGES_PER_PUSH + 1)}):
            with self.assertRaises(si.ImageRefusal, msg=str(bad)[:60]):
                si.resolve(bad)

    def test_grid_groups(self):
        one = {"path": str(self.png)}
        g = lambda k, **kw: {**one, "group": k, **kw}  # noqa: E731
        out = si.resolve({"layout": "grid", "images": [
            g("login", caption="before"), one, g("login", caption="after"),
            g("solo"), g(7), g(7)]})["images"]
        self.assertEqual([i.get("group") for i in out],
                         ["login", None, "login", None, "7", "7"])
        self.assertIn("[group x]", si.resolve(
            {"images": [g("x"), g("x")]})["text"])
        # no group field: payload identical to before
        plain = si.resolve({"images": [one, one]})
        self.assertTrue(all("group" not in i for i in plain["images"]))
        # compare and single never carry groups
        cmp_ = si.resolve({"layout": "compare", "images": [g("a"), g("a")]})
        self.assertTrue(all("group" not in i for i in cmp_["images"]))
        with self.assertRaisesRegex(si.ImageRefusal, "at most"):
            si.resolve({"images": [g("big")] * (si.MAX_GROUP_SIZE + 1)})

    def test_a_forged_id_in_a_push_is_refused(self):
        with self.assertRaises(si.ImageRefusal):
            si.resolve({"images": [{"id": "a" * 32}]})


class RefusalTests(Base):
    def test_non_image_is_refused_whatever_its_name(self):
        fake = self.tmp / "secrets.png"
        fake.write_text("root:x:0:0:root:/root:/bin/sh\n")
        with self.assertRaisesRegex(si.ImageRefusal, "not an image"):
            si.store_file(str(fake))
        self.assertFalse(si.store_dir().exists()
                         and any(si.store_dir().iterdir()))

    def test_svg_is_refused(self):
        svg = self.tmp / "x.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg">'
                       "<script>1</script></svg>")
        with self.assertRaisesRegex(si.ImageRefusal, "SVG"):
            si.store_file(str(svg))
        renamed = self.tmp / "x.png"
        renamed.write_text('<?xml version="1.0"?>\n<svg></svg>')
        with self.assertRaisesRegex(si.ImageRefusal, "SVG"):
            si.store_file(str(renamed))

    def test_missing_and_directory_paths_are_refused(self):
        with self.assertRaisesRegex(si.ImageRefusal, "no such file"):
            si.store_file(str(self.tmp / "nope.png"))
        with self.assertRaisesRegex(si.ImageRefusal, "not a regular file"):
            si.store_file(str(self.tmp))

    def test_oversize_is_refused(self):
        with mock.patch.object(si, "MAX_IMAGE_BYTES", 10):
            with self.assertRaisesRegex(si.ImageRefusal, "limit"):
                si.store_file(str(self.png))


class TraversalTests(Base):
    def test_read_rejects_anything_but_a_stored_id(self):
        si.store_file(str(self.png))
        for bad in ("../../etc/passwd", "..", "/etc/passwd", "a" * 31,
                    "a" * 33, "A" * 32, "a" * 31 + "/", "../" + "a" * 32,
                    "a" * 32 + ".png", "a" * 32 + "/../x", "",
                    "a" * 32 + "\x00"):
            with self.assertRaisesRegex(si.ImageRefusal, "no such image",
                                        msg=repr(bad)):
                si.read(bad, "full")

    def test_a_planted_file_in_the_store_dir_is_not_served(self):
        meta = si.store_file(str(self.png))
        (si.store_dir() / ("b" * 32 + ".txt")).write_text("not an image")
        with self.assertRaises(si.ImageRefusal):
            si.read("b" * 32, "full")
        self.assertEqual(si.read(meta["id"], "full")[0], "image/png")

    def test_screen_door_refuses_unstored_or_path_components(self):
        ok = si.resolve({"images": [{"path": str(self.png)}]})
        self.assertIsNone(si.refusal(ok))
        self.assertTrue(si.refusal({"type": "image",
                                    "images": [{"id": "c" * 32}]}))
        self.assertTrue(si.refusal({"type": "image",
                                    "images": [{"path": "/etc/passwd"}]}))
        self.assertTrue(si.refusal({"type": "image"}))
        self.assertIsNone(si.refusal({"type": "code"}))


class CapTests(Base):
    def test_oldest_first_and_spares_the_current_push(self):
        ids = []
        with mock.patch.object(si, "MAX_STORE_FILES", 3):
            for n in range(5):
                p = self.tmp / f"{n}.png"
                p.write_bytes(make_png(4 + n, 4))
                ids.append(si.store_file(str(p))["id"])
                t = time.time() - 1000 + n
                os.utime(si.store_dir() / f"{ids[-1]}.png", (t, t))
            si.prune(frozenset({ids[0]}))
        left = {f.name.split(".")[0] for f in si.store_dir().iterdir()}
        self.assertIn(ids[0], left)          # protected, though oldest
        self.assertTrue({ids[3], ids[4]} <= left)
        self.assertEqual(len(left), 3)
        self.assertNotIn(ids[1], left)

    def test_age_cap(self):
        meta = si.store_file(str(self.png))
        f = si.store_dir() / f"{meta['id']}.png"
        os.utime(f, (1, 1))
        si.prune()
        self.assertFalse(f.exists())


class PhoneVariantTests(Base):
    @unittest.skipUnless(shutil.which("sips"), "phone resizer is sips")
    def test_phone_variant_is_downscaled_jpeg(self):
        big = self.tmp / "big.png"
        big.write_bytes(make_png(2600, 1800, noise=True))
        meta = si.store_file(str(big))
        mime, full = si.read(meta["id"], "full")
        mime_fit, fit = si.read(meta["id"], "fit")
        self.assertEqual(mime, "image/png")
        self.assertEqual(len(full), big.stat().st_size)
        self.assertEqual(mime_fit, "image/jpeg")
        self.assertEqual(fit[:2], b"\xff\xd8")
        self.assertLess(len(fit), len(full) / 3)
        w, h = si.sniff(fit)[1:]
        self.assertEqual(max(w, h), si.FIT_LONG_EDGE)

    def test_no_resizer_never_sends_a_big_original_to_the_phone(self):
        with mock.patch.object(si.shutil, "which", lambda _n: None):
            big = self.tmp / "big.png"
            big.write_bytes(make_png(400, 400, noise=True))
            self.assertGreater(big.stat().st_size, si.FIT_PASSTHROUGH_BYTES)
            meta = si.store_file(str(big))
            with self.assertRaisesRegex(si.ImageRefusal, "phone-size"):
                si.read(meta["id"], "fit")
            self.assertEqual(
                si.read(si.store_file(str(self.png))["id"], "fit")[0],
                "image/png")

    def test_query_returns_base64_and_refuses_unknown(self):
        from vori.state.registry import HandlerError, Registry
        reg = Registry()
        si.register(reg)
        meta = si.store_file(str(self.png))
        out = reg.run_query("scratch.image",
                            {"id": meta["id"], "variant": "full"})
        self.assertEqual(base64.b64decode(out["data"]), self.png.read_bytes())
        with self.assertRaises(HandlerError) as e:
            reg.run_query("scratch.image", {"id": "../../etc/passwd"})
        self.assertEqual(e.exception.code, "not_found")


class RouteTests(Base):
    def setUp(self):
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

    def test_serves_the_stored_original_with_an_image_mime(self):
        meta = si.store_file(str(self.png))
        status, hdr, body = self.get(f"/scratch-img/{meta['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(hdr["Content-Type"], "image/png")
        self.assertEqual(body, self.png.read_bytes())
        self.assertEqual(hdr["X-Content-Type-Options"], "nosniff")

    def test_rejects_traversal_and_unknown_ids(self):
        si.store_file(str(self.png))
        for path in ("/scratch-img/../../../etc/passwd",
                     "/scratch-img/..%2f..%2fetc%2fpasswd",
                     "/scratch-img/%2e%2e/%2e%2e/etc/passwd",
                     "/scratch-img//etc/passwd", "/scratch-img/",
                     "/scratch-img/" + "a" * 32,
                     "/scratch-img/" + "a" * 32 + ".png",
                     "/scratch-img/" + "a" * 32 + "/../../x"):
            status, _h, body = self.get(path)
            self.assertIn(status, (403, 404), path)
            self.assertNotIn(b"root:", body, path)

    def test_never_serves_a_non_image_planted_in_the_store(self):
        d = si.store_dir()
        d.mkdir(parents=True)
        (d / ("d" * 32 + ".html")).write_text("<script>alert(1)</script>")
        (d / ("d" * 32 + ".svg")).write_text("<svg><script>1</script></svg>")
        self.assertEqual(self.get("/scratch-img/" + "d" * 32)[0], 404)

    def test_is_host_and_origin_gated(self):
        meta = si.store_file(str(self.png))
        url = f"/scratch-img/{meta['id']}"
        self.assertEqual(self.get(url, host="evil.example")[0], 403)
        self.assertEqual(
            self.get(url, {"Origin": "http://evil.example"})[0], 403)


class VerbTests(Base):
    def test_show_component_stores_refuses_and_stays_loud(self):
        from vori import tasks, taskctl, workers
        from vori.state import runtime
        import lane_repo
        runtime.reset()
        workers.SOCKET_PATH = os.path.join(tempfile.mkdtemp(), "img.sock")
        pool = workers.WorkerPool(
            on_event=lambda *a: None,
            store=tasks.TaskStore(root=tempfile.mkdtemp()))
        lane_repo.bind(pool)
        server = workers.VerbServer(pool)
        server.start()
        shown: list[dict] = []
        server.on_component = lambda obj: (shown.append(obj), (True, "shown"))[1]
        try:
            r = taskctl.request({"verb": "show-component", "component": {
                "type": "image",
                "images": [{"path": str(self.png), "caption": "hi"}]}},
                path=workers.SOCKET_PATH)
            self.assertTrue(r["ok"], r)
            self.assertTrue(shown[0]["images"][0]["id"])
            self.assertNotIn("path", shown[0]["images"][0])
            bad = self.tmp / "notes.txt"
            bad.write_text("hello")
            r = taskctl.request({"verb": "show-component", "component": {
                "type": "image", "images": [{"path": str(bad)}]}},
                path=workers.SOCKET_PATH)
            self.assertFalse(r["ok"])
            self.assertIn("not an image", r["error"])
            self.assertEqual(len(shown), 1)   # a refusal never reaches the screen
            r = taskctl.request({"verb": "show-component", "component": {
                "type": "imagee", "images": []}}, path=workers.SOCKET_PATH)
            self.assertFalse(r["ok"])
            self.assertIn("unknown component type", r["error"])
        finally:
            server.stop()


if __name__ == "__main__":
    unittest.main()
