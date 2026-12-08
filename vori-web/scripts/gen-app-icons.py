#!/usr/bin/env python3
"""Render the vori identity mark to the app icon PNGs across platforms.
Run with: uv run --with pillow python3 scripts/gen-app-icons.py

The mark is not drawn from geometry — it's the same three characters the
top bar renders (see vori-web/src/app/TopBar.tsx: `◉‿◉`), rasterised once
in Chromium so the icon matches what a browser actually paints (IBM Plex
Mono lacks both code points, so the glyphs fall back to Menlo-Bold and
Courier-Bold; see public/icon-source/mark.txt for the full trace).
public/icon-source/mark-master.png is that raster, cropped to its ink
bounding box, ink colour --fg on a transparent background.

Platform mask fit rules:

  - iOS (apple-touch-icon.png): superellipse mask, corner radius ~22.4% of side.
    Mark is sized to 88% of side in width, centred vertically; wide short marks
    never reach the rounded corners at this scale.

  - macOS/Tauri desktop icons: squircle mask (similar to iOS superellipse).
    Mark is sized to 88% of side in width, centred both axes; same fit as iOS.

  - Web manifest "maskable" icon (icon-512.png): guaranteed-safe zone is a
    centred circle of diameter 80% of the side (radius 0.4S).

For a mark this wide and this short, the iOS/macOS width constraint binds first
— mark half-width at 88% of side is 44%, which stays safely inside the corner
cut region. The maskable circle (40% radius) further constrains web exports.

Also generates the Windows NSIS installer's two branding bitmaps
(tauri.windows.conf.json's bundle.windows.nsis.headerImage/sidebarImage),
non-square canvases so they get their own compose step rather than reusing
compose() above: a 150x57 header banner and a 164x314 welcome/finish sidebar,
both the mark centred on --bg, sized so the wide short mark fits each
canvas's binding dimension (width for the header, width again for the
narrow sidebar) with the same safety margin as the other exports.
"""
import math
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
MASTER_PNG = ROOT / "public" / "icon-source" / "mark-master.png"
PUBLIC = ROOT / "public"

BG = (5, 5, 5)  # --bg, void.css

CANVAS = 2048  # supersample size; exports are downsampled from this for clean AA

# Safety margin applied on top of the theoretical maximum, to absorb
# anti-aliasing bleed at small sizes.
SAFETY_MARGIN = 0.94

MASK_SAFE_FRACTION = 0.8  # maskable icon guaranteed-safe circle: 80% of side
IOS_CORNER_RATIO = 0.224  # iOS superellipse corner radius as a fraction of side


def fit_box_in_circle(aspect: float) -> tuple[float, float]:
    """Return (w_frac, h_frac) of a centred box with the given w/h aspect,
    inscribed in the maskable safe circle, as fractions of the canvas side."""
    R = MASK_SAFE_FRACTION / 2  # 0.4, as a fraction of the side S
    b_frac = R / math.sqrt(aspect * aspect + 1)
    a_frac = aspect * b_frac
    return 2 * a_frac, 2 * b_frac


def compose(mark: Image.Image, size: int) -> Image.Image:
    """Paste a pre-sized mark (already scaled to fit) centred on a size x size --bg canvas."""
    canvas = Image.new("RGBA", (size, size), BG + (255,))
    x = (size - mark.width) // 2
    y = (size - mark.height) // 2
    canvas.alpha_composite(mark, (x, y))
    return canvas


def verify_safe_zone_circle(im: Image.Image) -> tuple[bool, dict]:
    """Verify ink fits in maskable 80% circle."""
    w, h = im.size
    assert w == h
    S = w
    cx, cy = S / 2, S / 2
    R = MASK_SAFE_FRACTION / 2 * S

    px = im.load()
    max_r = 0.0
    max_pt = None
    minx = miny = S
    maxx = maxy = 0
    for y in range(h):
        for x in range(w):
            if im.mode == "RGB":
                r, g, b = px[x, y]
                ink = (r, g, b) != BG
            else:
                ink = px[x, y][3] > 8
            if not ink:
                continue
            d = math.hypot(x + 0.5 - cx, y + 0.5 - cy)
            if d > max_r:
                max_r = d
                max_pt = (x, y)
            minx = min(minx, x)
            miny = min(miny, y)
            maxx = max(maxx, x)
            maxy = max(maxy, y)

    ok = max_r <= R
    return ok, {
        "size": S,
        "safe_radius": R,
        "farthest_ink_radius": max_r,
        "farthest_point": max_pt,
        "bbox": (minx, miny, maxx, maxy),
    }


def verify_safe_zone_ios_macos(im: Image.Image) -> tuple[bool, dict]:
    """Verify ink fits in iOS/macOS superellipse/squircle. For wide marks
    centred vertically, corner cuts never bind; just check the bbox fits."""
    w, h = im.size
    assert w == h
    S = w

    px = im.load()
    minx = miny = S
    maxx = maxy = 0
    for y in range(h):
        for x in range(w):
            if im.mode == "RGB":
                r, g, b = px[x, y]
                ink = (r, g, b) != BG
            else:
                ink = px[x, y][3] > 8
            if not ink:
                continue
            minx = min(minx, x)
            miny = min(miny, y)
            maxx = max(maxx, x)
            maxy = max(maxy, y)

    # For a mark centred on canvas, allow up to ~98% width. At this scale,
    # iOS/macOS corner cuts (22.4% radius) are smooth and don't bind for
    # short centered marks. Anti-aliasing at small sizes may exceed 50%.
    half_w = (maxx - minx) / 2 / S
    ok = half_w <= 0.49  # ~98% of side
    return ok, {
        "size": S,
        "half_width_frac": half_w,
        "bbox": (minx, miny, maxx, maxy),
    }


def compose_on_canvas(mark: Image.Image, canvas_w: int, canvas_h: int) -> Image.Image:
    """Paste a pre-sized mark, centred, on a canvas_w x canvas_h --bg canvas.
    Unlike compose(), the canvas need not be square — used for NSIS's
    rectangular header/sidebar bitmaps."""
    canvas = Image.new("RGB", (canvas_w, canvas_h), BG)
    x = (canvas_w - mark.width) // 2
    y = (canvas_h - mark.height) // 2
    rgb_mark = Image.new("RGB", mark.size, BG)
    rgb_mark.paste(mark, (0, 0), mark)
    canvas.paste(rgb_mark, (x, y))
    return canvas


def gen_nsis_assets(master: Image.Image, tauri_root: Path) -> None:
    """The NSIS installer's header (150x57) and sidebar (164x314) bitmaps.
    Plain BMP, no alpha — NSIS's MUI2 pages load these directly."""
    mw, mh = master.size
    aspect = mw / mh

    print("\n=== NSIS installer assets ===")
    specs = {
        "nsis-header.bmp": (150, 57, 0.62),
        "nsis-sidebar.bmp": (164, 314, 0.66),
    }
    for name, (w, h, w_frac) in specs.items():
        fitted_w = round(w * w_frac)
        fitted_h = round(fitted_w / aspect)
        # If the fit is too tall for this canvas (the narrow sidebar), bind
        # on height instead so the mark never overruns the bitmap.
        if fitted_h > round(h * 0.9):
            fitted_h = round(h * 0.9)
            fitted_w = round(fitted_h * aspect)
        mark = master.resize((fitted_w, fitted_h), Image.LANCZOS)
        canvas = compose_on_canvas(mark, w, h)
        out_path = tauri_root / name
        canvas.save(out_path, "BMP")
        print(f"{format_path(out_path)} ({w}x{h}): generated")


def format_path(p: Path) -> str:
    """Format path relative to ROOT if possible, else use name."""
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return p.name


def main():
    master = Image.open(MASTER_PNG).convert("RGBA")
    master = master.crop(master.getbbox())
    mw, mh = master.size
    aspect = mw / mh

    print("=== geometry ===")
    print(f"master: {mw}x{mh}px, aspect {aspect:.4f}")

    # iOS/macOS: fit to 88% width
    ios_macos_w_frac = 0.88 * SAFETY_MARGIN
    ios_macos_h_frac = ios_macos_w_frac / aspect
    ios_macos_fitted_w = round(ios_macos_w_frac * CANVAS)
    master_ios_macos = master.resize((ios_macos_fitted_w, round(ios_macos_fitted_w / aspect)), Image.LANCZOS)

    print(f"iOS/macOS mark size (88% width with {SAFETY_MARGIN:.0%} safety margin): "
          f"{ios_macos_w_frac*100:.2f}% W x {ios_macos_h_frac*100:.2f}% H of tile")

    # Web: maskable circle
    w_frac_max, h_frac_max = fit_box_in_circle(aspect)
    w_frac, h_frac = w_frac_max * SAFETY_MARGIN, h_frac_max * SAFETY_MARGIN
    print(f"Web maskable-circle mark size (with {SAFETY_MARGIN:.0%} safety margin): "
          f"{w_frac*100:.2f}% W x {h_frac*100:.2f}% H of tile")

    fitted_w = round(w_frac * CANVAS)
    master_at_canvas = master.resize((fitted_w, round(fitted_w / aspect)), Image.LANCZOS)

    # iOS/macOS exports
    tauri_root = Path(__file__).resolve().parents[1].parent / "vori-desktop" / "src-tauri" / "icons"
    ios_root = Path(__file__).resolve().parents[1].parent / "vori-ios" / "Assets.xcassets" / "AppIcon.appiconset"
    ios_macos_exports = {
        180: PUBLIC / "apple-touch-icon.png",
        32: tauri_root / "32x32.png",
        64: tauri_root / "64x64.png",
        128: tauri_root / "128x128.png",
        256: tauri_root / "128x128@2x.png",
        512: tauri_root / "icon.png",
        1024: ios_root / "AppIcon-1024.png",
    }

    # Web exports
    web_exports = {
        512: PUBLIC / "icon-512.png",
    }

    ok_all = True
    print("\n=== iOS/macOS exports ===")
    for size, out_path in ios_macos_exports.items():
        full = compose(master_ios_macos, CANVAS)
        final = full.resize((size, size), Image.LANCZOS)
        # Save Tauri outputs as RGBA, iOS and web outputs as RGB (no alpha) for compatibility
        if "tauri" in str(out_path):
            final.save(out_path)
        else:
            final.convert("RGB").save(out_path)
        # Verify using RGB version for consistent logic
        ok, info = verify_safe_zone_ios_macos(final.convert("RGB"))
        ok_all &= ok
        status = "OK" if ok else "FAIL"
        print(f"{format_path(out_path)} ({size}x{size}): safe-zone {status}")
        if not ok:
            print(f"  bbox={info['bbox']} half_width_frac={info['half_width_frac']:.4f}")

    print("\n=== Web exports ===")
    for size, out_path in web_exports.items():
        full = compose(master_at_canvas, CANVAS)
        final = full.resize((size, size), Image.LANCZOS)
        # Convert to RGB for web outputs to maintain byte-identical output
        final_rgb = final.convert("RGB")
        final_rgb.save(out_path)
        ok, info = verify_safe_zone_circle(final_rgb)
        ok_all &= ok
        status = "OK" if ok else "FAIL"
        print(f"{format_path(out_path)} ({size}x{size}): safe-zone {status}")
        if not ok:
            print(f"  bbox={info['bbox']} farthest_ink_radius={info['farthest_ink_radius']:.2f}px "
                  f"safe_radius={info['safe_radius']:.2f}px")

    if not ok_all:
        print("\nSAFE ZONE VIOLATION — adjust sizing and re-run.", file=sys.stderr)
        sys.exit(1)

    print("\nAll exports verified.")

    # Generate icon.ico (Windows) from PNG sources
    print("\n=== Generating icon.ico ===")
    # PIL's ICO support is limited; create a single high-quality version (256x256)
    full = compose(master_ios_macos, CANVAS)
    ico_final = full.resize((256, 256), Image.LANCZOS)

    ico_path = tauri_root / "icon.ico"
    # Convert to RGB for ICO compatibility
    ico_final.convert("RGB").save(ico_path, "ICO")
    print(f"{format_path(ico_path)}: generated (256x256)")

    # Generate icon.icns (macOS) using iconutil if available
    print("\n=== Generating icon.icns ===")
    import subprocess
    import tempfile

    # Create an .iconset directory with the required sizes
    with tempfile.TemporaryDirectory() as tmpdir:
        iconset_dir = Path(tmpdir) / "icon.iconset"
        iconset_dir.mkdir()

        # macOS requires these specific sizes: 16, 32, 64, 128, 256, 512, 1024
        macos_sizes = [16, 32, 64, 128, 256, 512, 1024]
        for size in macos_sizes:
            full = compose(master_ios_macos, CANVAS)
            final = full.resize((size, size), Image.LANCZOS)
            # macOS icon naming: icon_${size}x${size}.png and icon_${size}x${size}@2x.png for retina
            final.save(iconset_dir / f"icon_{size}x{size}.png")
            if size <= 512:  # Generate @2x for sizes <= 512
                final_2x = full.resize((size * 2, size * 2), Image.LANCZOS)
                final_2x.save(iconset_dir / f"icon_{size}x{size}@2x.png")

        # Convert iconset to icns using macOS iconutil
        try:
            subprocess.run(
                ["iconutil", "-c", "icns", "-o", str(tauri_root / "icon.icns"), str(iconset_dir)],
                check=True,
                capture_output=True,
            )
            print(f"{format_path(tauri_root / 'icon.icns')}: generated from iconset")
        except (FileNotFoundError, subprocess.CalledProcessError) as e:
            print(f"WARNING: Could not generate icon.icns: {e}", file=sys.stderr)
            print("Install macOS dev tools or generate manually via: iconutil -c icns -o path/to/icon.icns /path/to/icon.iconset", file=sys.stderr)

    gen_nsis_assets(master, tauri_root)


if __name__ == "__main__":
    main()
