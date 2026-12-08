import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, test } from 'vitest';
import { vscodeHost, type HostEvent } from '../app/host';
import { applyVscodeTheme, parseKind, sanitizeVars } from './vscodeTheme';

describe('sanitizeVars', () => {
  test('keeps --vscode-* colours and fonts, drops everything else', () => {
    expect(sanitizeVars({
      '--vscode-foreground': 'silver',
      '--vscode-font-family': '-apple-system, "Segoe UI", sans-serif',
      '--bg': 'red',                                 // not a VS Code name
      '--vscode-x': 'url(https://evil/x)',           // a fetch
      '--vscode-y': 'red; } body { display:none',    // a break-out
      '--vscode-z': 42,                              // not a string
    })).toEqual({
      '--vscode-foreground': 'silver',
      '--vscode-font-family': '-apple-system, "Segoe UI", sans-serif',
    });
  });
  test('anything that is not a plain object yields nothing', () => {
    expect(sanitizeVars(null)).toEqual({});
    expect(sanitizeVars(['--vscode-foreground'])).toEqual({});
    expect(sanitizeVars('x')).toEqual({});
  });
  test('an unknown kind is dark', () => {
    expect(parseKind('high-contrast-light')).toBe('high-contrast-light');
    expect(parseKind('neon')).toBe('dark');
  });
});

describe('applyVscodeTheme', () => {
  test('sets the variables and switches the mapping on', () => {
    const root = document.createElement('html');
    applyVscodeTheme(root, { '--vscode-foreground': 'gray' }, 'light');
    expect(root.style.getPropertyValue('--vscode-foreground')).toBe('gray');
    expect(root.dataset.theme).toBe('vscode');
    expect(root.dataset.vscodeKind).toBe('light');
  });
});

describe('the host', () => {
  test('passes the editor theme through, sanitised, and ignores an empty one', () => {
    const parent = { postMessage: () => {} };
    const seen: HostEvent[] = [];
    vscodeHost(parent).subscribe((e) => seen.push(e));
    const send = (data: unknown) =>
      window.dispatchEvent(Object.assign(new MessageEvent('message', { data }), { source: parent }));
    send({ v: 1, type: 'vars', kind: 'light', vars: { '--vscode-foreground': 'navy', '--evil': 'x' } });
    send({ v: 1, type: 'vars', kind: 'light', vars: { '--evil': 'x' } });
    expect(seen).toEqual([{ type: 'vars', kind: 'light', vars: { '--vscode-foreground': 'navy' } }]);
  });
});

describe('themes/vscode.css', () => {
  const css = readFileSync(join(__dirname, '..', 'themes', 'vscode.css'), 'utf8');
  // The :root block of dark.css is the full token set every base defines.
  const base = readFileSync(join(__dirname, '..', 'themes', 'dark.css'), 'utf8');
  const tokens = (src: string) => new Set([...src.matchAll(/^\s+(--[a-z-]+):/gm)].map((m) => m[1]));

  test('maps every token the Ginu bases define', () => {
    const mine = tokens(css.split("[data-theme='vscode'][")[0]);
    const theirs = tokens(base.split("[data-theme='dark-sky']")[0]);
    expect(theirs.size).toBeGreaterThan(20);
    for (const t of theirs) expect(mine, t).toContain(t);
  });
  test('surfaces, ink, borders and fonts come from the editor', () => {
    for (const v of ['--vscode-sideBar-background', '--vscode-input-background', '--vscode-descriptionForeground',
                     '--vscode-contrastBorder', '--vscode-button-background', '--vscode-font-family']) {
      expect(css).toContain(v);
    }
  });
  test('writes no font size', () => { expect(css).not.toMatch(/font-size/); });
});
