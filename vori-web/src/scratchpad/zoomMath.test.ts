import { describe, expect, test } from 'vitest';
import { FIT, actualScale, clampPan, clampScale, fitSize, maxScale, zoomAt } from './zoomMath';

const view = { w: 800, h: 600 };
const img = { w: 2000, h: 1000 };
const base = fitSize(img, view); // 800 x 400

describe('fit and actual size', () => {
  test('fit contains the picture and never enlarges it', () => {
    expect(base).toEqual({ w: 800, h: 400 });
    expect(fitSize({ w: 100, h: 50 }, view)).toEqual({ w: 100, h: 50 });
    expect(fitSize(img, { w: 0, h: 0 })).toEqual({ w: 0, h: 0 });
  });
  test('actual size is 1:1; a picture already at 1:1 toggles to 2x', () => {
    expect(actualScale(img, base)).toBe(2.5);
    expect(actualScale({ w: 100, h: 50 }, { w: 100, h: 50 })).toBe(2);
  });
  test('the range tops out past actual size and never below 4x', () => {
    expect(maxScale(img, base)).toBe(5);
    expect(maxScale({ w: 100, h: 50 }, { w: 100, h: 50 })).toBe(4);
  });
});

describe('clampScale', () => {
  test('holds inside [1, max] and survives garbage', () => {
    expect(clampScale(0.2, 5)).toBe(1);
    expect(clampScale(9, 5)).toBe(5);
    expect(clampScale(3, 5)).toBe(3);
    expect(clampScale(NaN, 5)).toBe(1);
    expect(clampScale(Infinity, 5)).toBe(1);
  });
});

describe('clampPan', () => {
  test('at fit the picture is pinned to the centre', () => {
    expect(clampPan({ s: 1, x: 300, y: -300 }, base, view)).toEqual({ s: 1, x: 0, y: 0 });
  });
  test('zoomed, it may travel only as far as its own edge', () => {
    // 800*2.5 = 2000 wide in an 800 view: ±600; 400*2.5 = 1000 tall in 600: ±200
    expect(clampPan({ s: 2.5, x: 9999, y: -9999 }, base, view)).toEqual({ s: 2.5, x: 600, y: -200 });
  });
  test('an axis the picture still fits inside stays centred', () => {
    // 1.2x: 960 wide (±80) but 480 tall in 600 view -> y pinned
    expect(clampPan({ s: 1.2, x: 50, y: 50 }, base, view)).toEqual({ s: 1.2, x: 50, y: 0 });
  });
});

describe('zoomAt', () => {
  test('the point under the cursor stays put', () => {
    const p = { x: 100, y: 50 };
    const z = zoomAt(FIT, 2, p.x, p.y, 5, base, view);
    // a point at p in the old layout is at p + (p-0)*... : content point c = (p - t)/s
    expect((p.x - z.x) / z.s).toBeCloseTo((p.x - FIT.x) / FIT.s);
  });
  test('cannot zoom past the ceiling or below fit', () => {
    expect(zoomAt(FIT, 99, 0, 0, 5, base, view).s).toBe(5);
    expect(zoomAt({ s: 2, x: 0, y: 0 }, 0.1, 0, 0, 5, base, view)).toEqual(FIT);
  });
  test('zooming back out re-centres what the pan no longer allows', () => {
    const z = zoomAt({ s: 2.5, x: 600, y: 0 }, 1.2, 0, 0, 5, base, view);
    expect(Math.abs(z.x)).toBeLessThanOrEqual(80);
  });
});
