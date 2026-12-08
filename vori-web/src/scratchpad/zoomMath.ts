/**
 * The arithmetic of the full-screen image view, kept apart from the gestures so
 * the clamping can be tested without a pointer.
 *
 * The picture is laid out at its "fit" size (contain, never upscaled) centred
 * in the viewport, then moved by `transform: translate(x, y) scale(s)` about
 * its own centre. So `s` is a multiple of the fit size: 1 is fit, and
 * `actualScale` is the multiple at which one image pixel is one screen pixel.
 */

export interface Size { w: number; h: number }
export interface Zoom { s: number; x: number; y: number }

export const MIN_SCALE = 1;
/** Never fewer than 4× fit, and always enough to go past actual size. */
export const MAX_FLOOR = 4;
export const FIT: Zoom = { s: MIN_SCALE, x: 0, y: 0 };

/** The size the picture takes at fit: contained, and never enlarged. */
export function fitSize(img: Size, view: Size): Size {
  if (img.w <= 0 || img.h <= 0 || view.w <= 0 || view.h <= 0) return { w: 0, h: 0 };
  const k = Math.min(view.w / img.w, view.h / img.h, 1);
  return { w: img.w * k, h: img.h * k };
}

/** Multiple of fit at which the image shows 1:1. A picture already shown 1:1
 *  at fit has no "actual size" to go to, so it toggles to 2×. */
export function actualScale(img: Size, base: Size): number {
  if (base.w <= 0) return 2;
  const a = img.w / base.w;
  return a > 1.01 ? a : 2;
}

export function maxScale(img: Size, base: Size): number {
  return Math.max(MAX_FLOOR, actualScale(img, base) * 2);
}

export const clampScale = (s: number, max: number) =>
  Number.isFinite(s) ? Math.min(max, Math.max(MIN_SCALE, s)) : MIN_SCALE;

/** Keep the picture covering the viewport along every axis it is larger than
 *  the viewport on; an axis it fits inside stays centred. */
export function clampPan(z: Zoom, base: Size, view: Size): Zoom {
  const lim = (b: number, v: number) => Math.max(0, (b * z.s - v) / 2);
  const lx = lim(base.w, view.w);
  const ly = lim(base.h, view.h);
  // `+ 0` folds -0 into 0
  return { s: z.s, x: Math.min(lx, Math.max(-lx, z.x)) + 0, y: Math.min(ly, Math.max(-ly, z.y)) + 0 };
}

/** Change the scale while holding the point under (px, py) — measured from the
 *  viewport centre — still under the finger or cursor. */
export function zoomAt(z: Zoom, next: number, px: number, py: number, max: number, base: Size, view: Size): Zoom {
  const s = clampScale(next, max);
  if (!Number.isFinite(px) || !Number.isFinite(py)) { px = 0; py = 0; }
  const k = s / z.s;
  return clampPan({ s, x: px - (px - z.x) * k, y: py - (py - z.y) * k }, base, view);
}
