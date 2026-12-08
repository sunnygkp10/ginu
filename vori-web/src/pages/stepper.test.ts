import { describe, expect, test } from 'vitest';
import { clamp, next, prev, stepAnchors, stepLabels, stepOf } from './stepper';

// default steps: one per section; nested anchors take their section's step
const SECTIONS = {
  steps: 3,
  anchors: [
    { id: 'a', label: 'A', step: 1 },
    { id: 'a-1', label: 'A one', step: 1 },
    { id: 'b', label: 'B', step: 2 },
    { id: 'c', label: 'C', step: 3 },
  ],
};
// data-step groups: two sections share step 1, a later one carries step 2
const GROUPED = {
  steps: 2,
  anchors: [
    { id: 'intro', label: 'Intro', step: 1 },
    { id: 'why', label: 'Why', step: 1 },
    { id: 'how', label: 'How', step: 2 },
    { id: 'how-detail', label: 'Detail', step: 2 },
  ],
};

describe('stepAnchors', () => {
  test('default steps give the first anchor of each section', () => {
    expect(stepAnchors(SECTIONS)).toEqual(['a', 'b', 'c']);
    expect(stepLabels(SECTIONS)).toEqual(['A', 'B', 'C']);
  });
  test('data-step groups give the first anchor of each group', () => {
    expect(stepAnchors(GROUPED)).toEqual(['intro', 'how']);
  });
  test('steps are ordered by step number, not by document order', () => {
    const m = { anchors: [{ id: 'z', label: 'Z', step: 2 }, { id: 'y', label: 'Y', step: 1 }] };
    expect(stepAnchors(m)).toEqual(['y', 'z']);
  });
  test('a missing or empty manifest has no steps', () => {
    expect(stepAnchors(null)).toEqual([]);
    expect(stepAnchors({})).toEqual([]);
    expect(stepAnchors({ anchors: null })).toEqual([]);
  });
});

describe('moving', () => {
  test('next at the last step and prev at the first return the same step', () => {
    expect(next(2, 3)).toBe(2);
    expect(prev(0, 3)).toBe(0);
    expect(next(0, 3)).toBe(1);
    expect(prev(2, 3)).toBe(1);
  });
  test('clamp bounds, truncates and survives garbage', () => {
    expect(clamp(-4, 5)).toBe(0);
    expect(clamp(9, 5)).toBe(4);
    expect(clamp(2.9, 5)).toBe(2);
    expect(clamp(NaN, 5)).toBe(0);
    expect(clamp(3, 0)).toBe(0);
  });
});

describe('stepOf', () => {
  test('a nested anchor takes its step', () => {
    expect(stepOf(SECTIONS, 'a-1')).toBe(0);
    expect(stepOf(GROUPED, 'how-detail')).toBe(1);
  });
  test('an unknown id is -1', () => {
    expect(stepOf(SECTIONS, 'nope')).toBe(-1);
    expect(stepOf(null, 'a')).toBe(-1);
  });
});
