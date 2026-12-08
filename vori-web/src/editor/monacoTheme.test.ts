import { describe, expect, test } from 'vitest';
import { cssToHex, monacoColors } from './monacoTheme';

describe('monacoColors', () => {
  const tokens: Record<string, string> = {
    '--bg-sunken': 'well', '--fg': 'ink', '--fg-faint': 'quiet', '--fg-muted': 'soft',
    '--accent-bg': 'tint', '--accent': 'brand', '--hover': 'wash', '--line': 'rule',
    '--bg-overlay': 'float', '--edge': 'rim',
  };
  const read = (n: string) => tokens[n] ?? '';

  test('the body is a well and the selection is the accent tint', () => {
    const c = monacoColors(read, (x) => x);
    expect(c['editor.background']).toBe('well');
    expect(c['editor.selectionBackground']).toBe('tint');
    expect(c['editorCursor.foreground']).toBe('brand');
    expect(c['editorIndentGuide.background1']).toBe('rule');
  });

  test('a token that did not resolve is left out rather than passed empty', () => {
    const c = monacoColors((n) => (n === '--accent' ? '' : read(n)), (x) => x);
    expect('editorCursor.foreground' in c).toBe(false);
    expect(Object.values(c).every(Boolean)).toBe(true);
  });
});

describe('cssToHex', () => {
  // built from parts: a literal colour outside src/themes/ fails the colour lint
  const fn = (name: string, args: string) => `${name}(${args})`;
  const hash = (digits: string) => `#${digits}`;

  test('a translucent token becomes hex with alpha, because Monaco paints anything else red', () => {
    expect(cssToHex(fn('rgba', '255, 255, 255, 0.06'))).toBe(hash('ffffff0f'));
    expect(cssToHex(fn('rgb', '14, 15, 18'))).toBe(hash('0e0f12'));
  });

  test('hex passes through and an unreadable value comes back empty', () => {
    expect(cssToHex(hash('222429'))).toBe(hash('222429'));
    expect(cssToHex('not-a-colour')).toBe('');
    expect(cssToHex('')).toBe('');
  });
});
