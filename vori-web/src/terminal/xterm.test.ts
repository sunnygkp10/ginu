import { afterEach, expect, test } from 'vitest';
import { themePalette } from './xterm';

afterEach(() => document.documentElement.removeAttribute('style'));

test('the terminal body is a well and its selection and cursor follow the accent', () => {
  const root = document.documentElement.style;
  root.setProperty('--bg-sunken', 'well-token');
  root.setProperty('--accent-bg', 'tint-token');
  root.setProperty('--accent', 'the-brand');
  const p = themePalette();
  expect(p.background).toBe('well-token');
  expect(p.selectionBackground).toBe('tint-token');
  expect(p.cursor).toBe('the-brand');
});
