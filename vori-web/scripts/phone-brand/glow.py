"""Glow backgrounds for the phone apps (iOS + Android), one set of colours.

Radial deep-green glow behind the face, fading to near-black at the edges (the "Vori" theme
tokens). Face and wordmark artwork are untouched; only the ground changes. Run after build.py (it rewrites ginu_splash.png fresh; this bakes the glow into it):
  uv run --with pillow --with numpy python glow.py
Writes: iOS AppIcon-1024 (opaque), iOS LaunchGlow (glow + lockup), Android ic_launcher_background
(adaptive layer) and ginu_splash (glow + lockup, for the Android 12 splash icon).
"""
import os
import numpy as np
from PIL import Image

R = os.path.abspath(os.path.join(os.path.dirname(__file__), '../../..')) + '/'
EDGE = np.array([0x08, 0x0a, 0x09], np.float32)   # near-black ground; also the solid splash/launch colour
CORE = np.array([0x1b, 0x4d, 0x38], np.float32)   # glow centre
IOS = R + 'vori-ios/Assets.xcassets/'
AND = R + 'vori-android/app/src/main/res/drawable-nodpi/'


def glow_t(w, h, cx, cy, radius):
    """Glow strength 0..1 (smoothstep), radius in px, centre in px."""
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    t = (1 - np.sqrt((x - cx) ** 2 + (y - cy) ** 2) / radius).clip(0, 1)
    return t * t * (3 - 2 * t)


def glow_rgba(w, h, cx, cy, radius):
    """CORE with alpha=t: over EDGE it equals mix(EDGE, CORE, t) exactly."""
    t = glow_t(w, h, cx, cy, radius)
    a = np.zeros((h, w, 4), np.float32); a[..., :3] = CORE; a[..., 3] = t * 255
    return Image.fromarray(np.clip(a + .5, 0, 255).astype(np.uint8), 'RGBA')


def glow_rgb(w, h, cx, cy, radius):
    t = glow_t(w, h, cx, cy, radius)[..., None]
    a = EDGE + (CORE - EDGE) * t
    a = a + (np.random.default_rng(1).random(a.shape, dtype=np.float32) - .5)  # dither, no banding
    return Image.fromarray(np.clip(a + .5, 0, 255).astype(np.uint8), 'RGB')


def fit(img, w):
    return img.resize((w, round(img.height * w / img.width)), Image.LANCZOS)


mark = Image.open(R + 'vori-web/public/icon-source/mark-master.png').convert('RGBA')
mark = mark.crop(mark.getbbox())

# iOS icon: same mark sizing as build.py, over the glow (radius .62 of the tile, centred on the face)
S = 1024
ic = glow_rgb(S, S, (S - 1) / 2, (S - 1) / 2, .62 * (S - 1))
m = fit(mark, round(S * 0.88 * 0.94))
ic.paste(m, ((S - m.width) // 2, (S - m.height) // 2), m)
ic.save(IOS + 'AppIcon.appiconset/AppIcon-1024.png')

# Android adaptive background: 108dp canvas, only the central 72dp is the "tile", so same glow at 1.5x
B = glow_rgb(S, S, (S - 1) / 2, (S - 1) / 2, .62 * (S - 1) * 2 / 3)
B.save(AND + 'ic_launcher_background.png')

# iOS launch: 3x canvas, lockup centred (as UIImageName draws it), glow behind it
lock = Image.open(IOS + 'GinuLockup.imageset/GinuLockup.png').convert('RGBA')
W = 3000
c = glow_rgba(W, W, W / 2, W / 2, 1000)
c.alpha_composite(lock, ((W - lock.width) // 2, (W - lock.height) // 2))
os.makedirs(IOS + 'LaunchGlow.imageset', exist_ok=True)
c.save(IOS + 'LaunchGlow.imageset/LaunchGlow.png')

# Android 12 splash icon: 288dp canvas at 4x; glow fades to nothing at the 192dp visible circle
sp = Image.open(AND + 'ginu_splash.png').convert('RGBA')
g = glow_rgba(1152, 1152, 576, 576, 384)
g.alpha_composite(sp)
g.save(AND + 'ginu_splash.png')
