/**
 * OKLab / OKLCH arithmetic for the palette scripts (gen-material-themes.mjs
 * and the user-line colour helper). Plain functions over `#rrggbb`, no
 * dependencies; the contrast maths is the same WCAG 2.x formula as
 * src/themes/contrast.ts.
 */

const toLin = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const fromLin = (c) => (c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055);

export function hexToRgb(hex) {
  const h = hex.replace('#', '');
  return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
}

export function rgbToHex(rgb) {
  return '#' + rgb.map((c) => Math.max(0, Math.min(255, Math.round(c))).toString(16).padStart(2, '0')).join('');
}

export function rgbToOklab([r, g, b]) {
  const [lr, lg, lb] = [r, g, b].map((c) => toLin(c / 255));
  const l = Math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb);
  const m = Math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb);
  const s = Math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb);
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ];
}

function oklabToLinear([L, a, b]) {
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ];
}

export function hexToOklch(hex) {
  const [L, a, b] = rgbToOklab(hexToRgb(hex));
  return [L, Math.hypot(a, b), ((Math.atan2(b, a) * 180) / Math.PI + 360) % 360];
}

/** OKLCH to hex, pulling chroma in until the colour fits sRGB. */
export function oklchToHex(L, C, h) {
  let c = C;
  for (;;) {
    const rad = (h * Math.PI) / 180;
    const lin = oklabToLinear([L, c * Math.cos(rad), c * Math.sin(rad)]);
    if (lin.every((v) => v >= -1e-4 && v <= 1 + 1e-4) || c <= 0) {
      return rgbToHex(lin.map((v) => fromLin(Math.max(0, Math.min(1, v))) * 255));
    }
    c -= 0.002;
  }
}

export function luminance(hex) {
  const [r, g, b] = hexToRgb(hex).map((c) => toLin(c / 255));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(a, b) {
  const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}

/** Perceptual distance in OKLab — roughly 0.02 is a just-noticeable step. */
export function deltaE(a, b) {
  const p = rgbToOklab(hexToRgb(a));
  const q = rgbToOklab(hexToRgb(b));
  return Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
}

export function mix(a, b, t) {
  const p = hexToRgb(a);
  const q = hexToRgb(b);
  return rgbToHex(p.map((c, i) => c * t + q[i] * (1 - t)));
}

// -- CIELAB tone math (Material 3) ------------------------------------------
// M3's "tone" is CIELAB L*: tone 0 is black, 100 white, and the contrast
// between two tones is fixed whatever their hue. HCT holds hue and chroma in
// CAM16; this port holds them in CIELAB LCh, which keeps every tone exact
// (and so every contrast M3 promises) at the cost of slightly different
// hue/chroma steps than the reference library.

const D65 = [0.95047, 1, 1.08883];
const labF = (t) => (t > 216 / 24389 ? Math.cbrt(t) : (24389 / 27 * t + 16) / 116);
const labFInv = (f) => (f ** 3 > 216 / 24389 ? f ** 3 : (116 * f - 16) / (24389 / 27));

export function hexToLch(hex) {
  const [r, g, b] = hexToRgb(hex).map((c) => toLin(c / 255));
  const xyz = [
    0.4124564 * r + 0.3575761 * g + 0.1804375 * b,
    0.2126729 * r + 0.7151522 * g + 0.072175 * b,
    0.0193339 * r + 0.119192 * g + 0.9503041 * b,
  ].map((v, i) => labF(v / D65[i]));
  const L = 116 * xyz[1] - 16;
  const A = 500 * (xyz[0] - xyz[1]);
  const B = 200 * (xyz[1] - xyz[2]);
  return [L, Math.hypot(A, B), ((Math.atan2(B, A) * 180) / Math.PI + 360) % 360];
}

function lchToLinear(L, C, h) {
  const rad = (h * Math.PI) / 180;
  const fy = (L + 16) / 116;
  const fx = fy + (C * Math.cos(rad)) / 500;
  const fz = fy - (C * Math.sin(rad)) / 200;
  const [x, y, z] = [labFInv(fx) * D65[0], labFInv(fy) * D65[1], labFInv(fz) * D65[2]];
  return [
    3.2404542 * x - 1.5371385 * y - 0.4985314 * z,
    -0.969266 * x + 1.8760108 * y + 0.041556 * z,
    0.0556434 * x - 0.2040259 * y + 1.0572252 * z,
  ];
}

/** A tone of a hue: L* exact, chroma reduced until it fits sRGB (as HCT
 *  does — tone and hue are kept, chroma gives). */
export function tone(h, C, T) {
  let c = C;
  for (;;) {
    const lin = lchToLinear(T, c, h);
    if (lin.every((v) => v >= -1e-4 && v <= 1 + 1e-4) || c <= 0) {
      return rgbToHex(lin.map((v) => fromLin(Math.max(0, Math.min(1, v))) * 255));
    }
    c -= 0.5;
  }
}
