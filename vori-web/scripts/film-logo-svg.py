#!/usr/bin/env python3
"""
C1 SVGs of the Ginu lockup, built from the measurements and PNGs that
scripts/film-logo-assets.mjs exported from the real app.

  uv run --with fonttools --with brotli --with pillow --with numpy python scripts/film-logo-svg.py

GINU is outlined from the shipped Syncopate 700 file, BETA from the shipped
IBM Plex Mono 500 file (both OFL/licensed in public/fonts). The face glyph
◉‿◉ is NOT in any shipped font — the app draws it with an OS fallback — so it
is redrawn as geometry (two ring-and-dot eyes, a smile traced from the 12x
render). Placement of the outlined text is locked to the PNG's own ink box.
"""
import json, pathlib
from fontTools.ttLib import TTFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / 'out/film-assets'
M = json.loads((OUT / 'measurements.json').read_text())
PAD = 2
INK = '#282438'; BETA = '#c2440a'
x0 = min(M[k]['x'] for k in ('face', 'name', 'beta')) - PAD
y0 = min(M[k]['y'] for k in ('face', 'name', 'beta')) - PAD
x1 = max(M[k]['x'] + M[k]['w'] for k in ('face', 'name', 'beta')) + PAD
y1 = max(M[k]['y'] + M[k]['h'] for k in ('face', 'name', 'beta')) + PAD
W, H = x1 - x0, y1 - y0

lock = Image.open(OUT / 'ginu-lockup@12x.png').convert('RGBA'); lp = lock.load()
def ink_box(pred, box):
    xs, ys = [], []
    for y in range(max(0, int(box[1] * 12)), min(lock.size[1], int(box[3] * 12))):
        for x in range(max(0, int(box[0] * 12)), min(lock.size[0], int(box[2] * 12))):
            if pred(lp[x, y]): xs.append(x); ys.append(y)
    return min(xs) / 12, min(ys) / 12, max(xs) / 12 + 1 / 12, max(ys) / 12 + 1 / 12
dark = lambda p: p[3] > 128 and p[0] < 90 and p[2] < 110

def outline(font, text, size, track, kern_none=True):
    t = TTFont(font); gs = t.getGlyphSet(); cmap = t.getBestCmap(); upm = t['head'].unitsPerEm
    s = size / upm; x = 0; d = []
    for ch in text:
        g = cmap[ord(ch)]; pen = SVGPathPen(gs, ntos=lambda v: f'{v:.3f}')
        gs[g].draw(TransformPen(pen, (s, 0, 0, -s, x, 0)))
        d.append(pen.getCommands()); x += gs[g].width * s + track
    return ' '.join(d)

def path_bbox(d, text_font, text, size, track):  # ink bbox of the outlined run, via a BoundsPen
    from fontTools.pens.boundsPen import BoundsPen
    t = TTFont(text_font); gs = t.getGlyphSet(); cmap = t.getBestCmap(); s = size / t['head'].unitsPerEm
    x = 0; bb = [1e9, 1e9, -1e9, -1e9]
    for ch in text:
        g = cmap[ord(ch)]; bp = BoundsPen(gs); gs[g].draw(bp)
        if bp.bounds:
            a, b, c, e = bp.bounds
            bb = [min(bb[0], x + a * s), min(bb[1], -e * s), max(bb[2], x + c * s), max(bb[3], -b * s)]
        x += gs[g].width * s + track
    return bb

FONTS = ROOT / 'public/fonts'
# --- GINU: outline, then lock its ink box to the PNG's (frame coordinates, css px)
nm = M['name']
fs_name = 18.5098
ginu_d = outline(FONTS / 'syncopate-700-latin.woff2', 'GINU', fs_name, M['ls'])
ob = path_bbox(ginu_d, FONTS / 'syncopate-700-latin.woff2', 'GINU', fs_name, M['ls'])
nx0, ny0, nx1, ny1 = ink_box(dark, (nm['x'] - x0 - 1, 0, nm['x'] + nm['w'] - x0 + 1, H))
gx, gy = nx0 - ob[0], ny1 - ob[3]  # align left edge and baseline-side edge

# --- BETA label
bt = M['beta']; bx, by = bt['x'] - x0, bt['y'] - y0
orange = lambda p: p[3] > 128 and p[0] > 150 and p[2] < 90
tx0, ty0, tx1, ty1 = ink_box(orange, (bx + 4, by + 2, bx + bt['w'] - 4, by + bt['h'] - 2))
beta_font = FONTS / 'ibmplexmono-500-latin.woff2'
beta_d = outline(beta_font, 'BETA', 8, 0.48)
bb = path_bbox(beta_d, beta_font, 'BETA', 8, 0.48)
bgx, bgy = tx0 - bb[0], ty1 - bb[3]

# --- face: eyes as ring + dot (measured from the 12x render), smile traced
fi = Image.open(OUT / 'ginu-face@12x.png'); fa = fi.split()[3]; fp = fa.load()
fox, foy = M['face']['x'] - PAD - x0, M['face']['y'] - PAD - y0   # face image origin in frame
def f(v, o): return v / 12 + o
cy = 120.5
eyes = ''
for cx in (77, 288):
    eyes += (f'<circle cx="{f(cx,fox):.3f}" cy="{f(cy,foy):.3f}" r="{47/12:.3f}" fill="none" stroke="{INK}" stroke-width="{10/12:.3f}"/>'
             f'<circle cx="{f(cx,fox):.3f}" cy="{f(cy,foy):.3f}" r="{34/12:.3f}" fill="{INK}"/>')
import numpy as np
tx, tt, tb = [], [], []
for x in range(132, 236):
    ys = [y for y in range(150, fi.size[1]) if fp[x, y] > 128]
    if ys: tx.append(x); tt.append(min(ys)); tb.append(max(ys) + 1)
# degree-4 fits: the traced edges are 1/12 px quantised, the fit is the clean curve
ft, fb = np.polyfit(tx, tt, 4), np.polyfit(tx, tb, 4)
xs = np.linspace(tx[0], tx[-1], 48)
top = list(zip(xs, np.polyval(ft, xs))); bot = list(zip(xs, np.polyval(fb, xs)))
pts = top + bot[::-1]
smile = 'M' + ' L'.join(f'{f(x,fox):.3f} {f(y,foy):.3f}' for x, y in pts) + ' Z'

def svg(parts, w, h, ox=0, oy=0):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.3f}" height="{h:.3f}" viewBox="{ox:.3f} {oy:.3f} {w:.3f} {h:.3f}">'
            + parts + '</svg>\n')

face_parts = f'<g>{eyes}<path d="{smile}" fill="{INK}" stroke="{INK}" stroke-width="0.2" stroke-linejoin="round"/></g>'
full = (face_parts
        + f'<path transform="translate({gx:.3f} {gy:.3f})" d="{ginu_d}" fill="{INK}"/>'
        + f'<rect x="{bx+.5:.3f}" y="{by+.5:.3f}" width="{bt["w"]-1:.3f}" height="{bt["h"]-1:.3f}" rx="3.5" fill="{BETA}" fill-opacity="0.08" stroke="{BETA}" stroke-width="1"/>'
        + f'<path transform="translate({bgx:.3f} {bgy:.3f})" d="{beta_d}" fill="{BETA}"/>')
(OUT / 'ginu-lockup.svg').write_text(svg(full, W, H))
fw, fh = fi.size[0] / 12, fi.size[1] / 12
(OUT / 'ginu-face.svg').write_text(svg(face_parts, fw, fh, fox, foy))
print('svg written', W, H)
