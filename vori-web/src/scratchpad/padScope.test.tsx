/**
 * One source for the pad's light/dark: `useView.padLight`, read once per pane
 * (PadScope) and handed down by context. Nothing takes a `light` prop and
 * nothing reads the document root for colour, so a renderer a new push brings
 * in can't get it wrong, and the full-screen paths follow the same toggle.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';

const qr = vi.hoisted(() => ({ toCanvas: vi.fn(async () => undefined) }));
vi.mock('qrcode', () => ({ default: qr }));
const mermaidApi = vi.hoisted(() => ({
  initialize: vi.fn(),
  render: vi.fn(async (_id: string, src: string) => ({ svg: `<svg data-src="${encodeURIComponent(src)}"></svg>` })),
}));
vi.mock('mermaid', () => ({ default: mermaidApi }));
const monaco = vi.hoisted(() => {
  const ed = {
    onDidChangeCursorSelection: vi.fn(), createDecorationsCollection: () => ({ set: vi.fn(), clear: vi.fn() }),
    dispose: vi.fn(), updateOptions: vi.fn(), revealLineInCenter: vi.fn(),
  };
  return { defineTheme: vi.fn(), create: vi.fn((..._a: unknown[]) => ed), setTheme: vi.fn() };
});
vi.mock('monaco-editor/esm/vs/editor/editor.api', () => ({
  editor: { defineTheme: monaco.defineTheme, create: monaco.create, setTheme: monaco.setTheme },
}));

import { renderWithProviders as render } from '../testUtils';
import { useView } from '../store/view';
import { PadScope } from './padEngage';
import { ComponentRenderer } from './renderers';
import MonacoPane from '../editor/MonacoPane';
import { FullScreenOverlay } from './FullScreenOverlay';
import Mermaid from './Mermaid';

const setLight = (padLight: boolean) => act(() => useView.getState().set({ padLight }));
const css = readFileSync(join(__dirname, '../index.css'), 'utf8');

beforeEach(() => {
  qr.toCanvas.mockClear(); mermaidApi.initialize.mockClear(); mermaidApi.render.mockClear();
  monaco.defineTheme.mockClear(); monaco.create.mockClear();
  useView.getState().set({ theme: 'dark-iris', padLight: false });
});

describe('QR draws in the pad palette', () => {
  const ui = () => render(<PadScope><ComponentRenderer obj={{ type: 'qr', url: 'https://example.com/pair' } as never} /></PadScope>);

  test('reads its colours off its own host, never the document root', async () => {
    useView.getState().set({ padLight: true });
    const spy = vi.spyOn(window, 'getComputedStyle');
    ui();
    await waitFor(() => expect(qr.toCanvas).toHaveBeenCalled());
    expect(spy.mock.calls.some(([el]) => el === document.documentElement)).toBe(false);
    const host = spy.mock.calls.map(([el]) => el as Element).find((el) => el.closest('[data-theme="light-iris"]'));
    expect(host).toBeTruthy();
    spy.mockRestore();
  });

  test('redraws when the pad toggles', async () => {
    ui();
    await waitFor(() => expect(qr.toCanvas).toHaveBeenCalledTimes(1));
    setLight(true);
    await waitFor(() => expect(qr.toCanvas).toHaveBeenCalledTimes(2));
  });
});

describe('Mermaid follows the toggle, in the pad and in full screen', () => {
  test('inline: paper means darkMode false, and it comes back', async () => {
    render(<PadScope><Mermaid source="flowchart LR\n a-->b" /></PadScope>);
    await waitFor(() => expect(mermaidApi.render).toHaveBeenCalledTimes(1));
    expect(mermaidApi.initialize.mock.calls.at(-1)![0].themeVariables.darkMode).toBe(true);
    setLight(true);
    await waitFor(() => expect(mermaidApi.render).toHaveBeenCalledTimes(2));
    expect(mermaidApi.initialize.mock.calls.at(-1)![0].themeVariables.darkMode).toBe(false);
    setLight(false);
    await waitFor(() => expect(mermaidApi.render).toHaveBeenCalledTimes(3));
    expect(mermaidApi.initialize.mock.calls.at(-1)![0].themeVariables.darkMode).toBe(true);
  });

  test('the open full-screen diagram flips scope and is redrawn when toggled', async () => {
    render(<PadScope><Mermaid source="flowchart LR\n a-->b" /></PadScope>);
    const card = await screen.findByRole('button', { name: 'open diagram full screen' });
    act(() => card.click());
    expect(screen.getByTestId('fullscreen-overlay')).not.toHaveAttribute('data-theme');
    setLight(true);
    expect(screen.getByTestId('fullscreen-overlay')).toHaveAttribute('data-theme', 'light-iris');
    await waitFor(() => expect(mermaidApi.render).toHaveBeenCalledTimes(2));
  });
});

describe('full screen takes the scope from the pad, at open and after', () => {
  test('opened while light: the Light base', () => {
    useView.getState().set({ padLight: true });
    render(<PadScope><FullScreenOverlay title="t" onClose={() => {}}><span>x</span></FullScreenOverlay></PadScope>);
    expect(screen.getByTestId('fullscreen-overlay')).toHaveAttribute('data-theme', 'light-iris');
  });
  test('the pad\'s light scope is the Light base in the app\'s own accent, and the app theme is untouched', () => {
    useView.getState().set({ theme: 'dark-rose', padLight: true });
    render(<PadScope><span>x</span></PadScope>);
    expect(document.querySelector('[data-theme="light-rose"]')).not.toBeNull();
    expect(document.documentElement.dataset.theme).toBe('dark-rose');
    useView.getState().set({ theme: 'system:teal' });
    expect(document.querySelector('[data-theme="light-teal"]')).not.toBeNull();
  });
  test('a push never turns light on', () => {
    render(<PadScope><ComponentRenderer obj={{ type: 'markdown', text: 'hi' } as never} /></PadScope>);
    expect(document.querySelector('[data-theme="light-iris"]')).toBeNull();
  });
});

describe('Monaco takes its theme from the pad scope', () => {
  const ui = () => render(<PadScope><MonacoPane text="x" language="markdown" /></PadScope>);

  test('paper pad: a light base, under its own name', async () => {
    useView.getState().set({ padLight: true });
    ui();
    await waitFor(() => expect(monaco.defineTheme).toHaveBeenCalled());
    const [name, def] = monaco.defineTheme.mock.calls.at(-1)! as unknown as [string, { base: string }];
    expect(def.base).toBe('vs');
    expect(name).toBe('vori-pad-light-iris');
    expect(monaco.create.mock.calls.at(-1)![1]).toMatchObject({ theme: 'vori-pad-light-iris' });
  });

  test('app-theme pad: dark base, and the name differs from the paper one and from the agent builder\'s', async () => {
    ui();
    await waitFor(() => expect(monaco.defineTheme).toHaveBeenCalled());
    const [name, def] = monaco.defineTheme.mock.calls.at(-1)! as unknown as [string, { base: string }];
    expect(def.base).toBe('vs-dark');
    expect(name).toBe('vori-pad');
    expect(name).not.toBe('dark-iris'); // MonacoEditField's
  });

  test('a light app root does not make a dark-scoped pad light: only the scope decides', async () => {
    document.documentElement.dataset.theme = 'light-iris';
    ui();
    await waitFor(() => expect(monaco.defineTheme).toHaveBeenCalled());
    expect((monaco.defineTheme.mock.calls.at(-1)! as unknown as [string, { base: string }])[1].base).toBe('vs');
    document.documentElement.dataset.theme = 'dark-iris';
  });

  test('redraws when the pad toggles', async () => {
    ui();
    await waitFor(() => expect(monaco.create).toHaveBeenCalledTimes(1));
    setLight(true);
    await waitFor(() => expect(monaco.create).toHaveBeenCalledTimes(2));
  });
});

describe('derived tokens re-derive in ANY scope', () => {
  const block = (css.match(/:root,\s*\[data-theme\]\s*\{([^}]*)\}/) ?? [])[1] ?? '';
  test.each(['--bg-hover', '--bg-hover-raised', '--border-focus', '--ide'])('%s is declared on :root, [data-theme]', (t) => {
    expect(block).toContain(`${t}:`);
  });
  test('the pad no longer re-declares them by hand', () => {
    expect(css).not.toMatch(/\.vori-pad-light\s*\{/);
  });
  test('every Light palette tells the browser it is light (scrollbars, form controls)', () => {
    const light = readFileSync(join(__dirname, '..', 'themes', 'light.css'), 'utf8');
    expect(light.match(/color-scheme:\s*light/g)).toHaveLength(6);
  });
});

describe('no renderer takes a light prop', () => {
  test.each(['MarkdownView.tsx', 'Mermaid.tsx', 'renderers.tsx', '../editor/MonacoPane.tsx', '../extensions/surfaces/SurfaceFrame.tsx'])('%s', (f) => {
    const src = readFileSync(join(__dirname, f), 'utf8');
    expect(src).not.toMatch(/\blight\??:\s*boolean/);
    expect(src).not.toMatch(/\blight=\{/);
  });
  test('Scratchpad.tsx hands light to its own sun buttons and to nothing else', () => {
    const src = readFileSync(join(__dirname, 'Scratchpad.tsx'), 'utf8');
    const passed = src.split('\n').filter((l) => /\blight=\{/.test(l) && !l.includes('LightModeButton'));
    expect(passed).toEqual([]);
  });
});

describe('the pairing pane follows the toggle too', () => {
  test('a QR on paper scans best', async () => {
    useView.getState().set({ padLight: true });
    const { Scratchpad } = await import('./Scratchpad');
    render(<Scratchpad occupant={{ kind: 'pairing', url: 'https://example.com/p', passcode: '123' }} onClose={() => {}} />);
    expect(screen.getByText(/passcode 123/).closest('[data-theme]')).toHaveAttribute('data-theme', 'light-iris');
  });
});
