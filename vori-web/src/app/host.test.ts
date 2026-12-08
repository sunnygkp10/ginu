import { afterEach, describe, expect, test, vi } from 'vitest';
import { vscodeHost } from './host';

function fromParent(parent: object, data: unknown) {
  window.dispatchEvent(Object.assign(new MessageEvent('message', { data }), { source: parent }));
}

afterEach(() => vi.useRealTimers());

describe('vscodeHost', () => {
  test('every page→host message carries v:1 and goes to the parent', () => {
    const parent = { postMessage: vi.fn() };
    const h = vscodeHost(parent);
    h.openPath('/a/b.ts', null);
    h.ready(['ide_open']);
    h.openVori('/tasks');
    h.openVori('//evil.example');
    expect(parent.postMessage.mock.calls.map((c) => c[0])).toEqual([
      { v: 1, type: 'open', path: '/a/b.ts', line: null },
      { v: 1, type: 'ready', acts: ['ide_open'] },
      { v: 1, type: 'openVori', path: '/tasks' },
    ]);
  });

  test('openExternal sends only http, https and mailto to the host', () => {
    const parent = { postMessage: vi.fn() };
    const h = vscodeHost(parent);
    h.openExternal('https://example.com/a');
    h.openExternal('mailto:a@example.com');
    h.openExternal('javascript:alert(1)');
    h.openExternal('/relative');
    expect(parent.postMessage.mock.calls.map((c) => c[0])).toEqual([
      { v: 1, type: 'openExternal', url: 'https://example.com/a' },
      { v: 1, type: 'openExternal', url: 'mailto:a@example.com' },
    ]);
  });

  test('confirmPaths resolves with the host answer, matched by id', async () => {
    const parent = { postMessage: vi.fn() };
    const h = vscodeHost(parent);
    const p = h.confirmPaths(['src/a.ts', 'src/a.ts', 'nope.ts']);
    const sent = parent.postMessage.mock.calls[0][0] as { id: number; paths: string[] };
    expect(sent.paths).toEqual(['src/a.ts', 'nope.ts']);
    fromParent(parent, { v: 1, type: 'confirmed', id: sent.id + 99, paths: [{ path: 'x', abs: '/x' }] });
    fromParent(parent, { v: 1, type: 'confirmed', id: sent.id, paths: [{ path: 'src/a.ts', abs: '/w/src/a.ts' }] });
    expect(await p).toEqual([{ path: 'src/a.ts', abs: '/w/src/a.ts' }]);
  });

  test('a host that never answers leaves the code plain', async () => {
    vi.useFakeTimers();
    const h = vscodeHost({ postMessage: vi.fn() });
    const p = h.confirmPaths(['a.ts']);
    await vi.advanceTimersByTimeAsync(6_000);
    expect(await p).toEqual([]);
  });

  test('host messages from another source, another version or an unknown type are dropped', () => {
    const parent = { postMessage: vi.fn() };
    const h = vscodeHost(parent);
    const got = vi.fn();
    h.subscribe(got);
    fromParent({}, { v: 1, type: 'showTab', tab: 'evil' });          // wrong source
    fromParent(parent, { v: 2, type: 'showTab', tab: 'x' });         // wrong version
    fromParent(parent, { v: 1, type: 'launch', tab: 'x' });          // unknown type
    fromParent(parent, { v: 1, type: 'showTab', tab: 7 });           // bad field
    expect(got).not.toHaveBeenCalled();
    fromParent(parent, { v: 1, type: 'showTab', tab: 'vscode-app-2' });
    expect(got).toHaveBeenCalledWith({ type: 'showTab', tab: 'vscode-app-2' });
  });

  test('focus reports pass through typed, and a malformed one is dropped', () => {
    const parent = { postMessage: vi.fn() };
    const h = vscodeHost(parent);
    const got = vi.fn();
    h.subscribe(got);
    fromParent(parent, { v: 1, type: 'focus', focused: 'yes', ts: 5 });
    fromParent(parent, { v: 1, type: 'focus', focused: true, ts: 'now' });
    expect(got).not.toHaveBeenCalled();
    fromParent(parent, { v: 1, type: 'focus', focused: false, ts: 5 });
    expect(got).toHaveBeenCalledWith({ type: 'focus', focused: false, ts: 5 });
  });
});
