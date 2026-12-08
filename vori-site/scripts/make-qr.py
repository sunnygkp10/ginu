"""Regenerate the download QR SVGs (iOS TestFlight, Android group and opt-in).

The QR is a static asset made here, once, so the page never calls a QR service
and the visitor's browser never sends the link anywhere. Run with a Python that
has the `qrcode` package; commit the SVG.

    python vori-site/scripts/make-qr.py

The links are read from src/content/install.mjs so the code and the picture cannot
disagree; the script refuses if it cannot find exactly one of each.
"""
import pathlib
import re

import qrcode
import qrcode.image.svg

ROOT = pathlib.Path(__file__).resolve().parent.parent
source = (ROOT / "src/content/install.mjs").read_text()


def link(name):
    found = re.findall(rf"{name} = '([^']+)'", source)
    if len(found) != 1:
        raise SystemExit(f"expected one {name} in install.mjs, found {len(found)}")
    return found[0]


TARGETS = {
    "qr-ios.svg": link("testflightUrl"),
    "qr-android-group.svg": link("androidGroupUrl"),
    "qr-android-optin.svg": link("androidOptInUrl"),
}

for name, url in TARGETS.items():
    out = ROOT / "public/download" / name
    out.parent.mkdir(parents=True, exist_ok=True)
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0, box_size=10)
    qr.add_data(url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    n = len(matrix)
    cells = "".join(
        f"M{x},{y}h1v1h-1z" for y, row in enumerate(matrix) for x, on in enumerate(row) if on
    )
    out.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">'
        f'<path fill="#000" d="{cells}"/></svg>\n'
    )
    print(f"wrote {out} ({n}x{n} modules)")
