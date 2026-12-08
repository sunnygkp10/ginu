import { beforeEach, describe, expect, test, vi } from 'vitest';
import { reloadForBundle, UI_RELOAD_FLAG } from './uiBundle';

function memory() {
  const m = new Map<string, string>();
  return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) };
}

describe('reloadForBundle (docs/design/remote-ui-versioning.md D2)', () => {
  const reload = vi.fn();
  beforeEach(() => reload.mockClear());

  test('reloads once when the relay names a different bundle', () => {
    const storage = memory();
    expect(reloadForBundle({ ui_bundle: '0.4.1' }, '0.4.0', reload, storage)).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(storage.getItem(UI_RELOAD_FLAG)).toBe('1');
  });

  test('the loop guard: a second mismatch in the same tab session does not reload', () => {
    const storage = memory();
    reloadForBundle({ ui_bundle: '0.4.1' }, '0.4.0', reload, storage);
    expect(reloadForBundle({ ui_bundle: '0.4.1' }, '0.4.0', reload, storage)).toBe(false);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  test('no reload when the bundle matches', () => {
    expect(reloadForBundle({ ui_bundle: '0.4.0' }, '0.4.0', reload, memory())).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });

  test('no reload on the desktop build, which has no bundle id', () => {
    expect(reloadForBundle({ ui_bundle: '0.4.0' }, '', reload, memory())).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });

  test('no reload against an older relay, which sends no ui_bundle', () => {
    const storage = memory();
    expect(reloadForBundle({}, '0.4.0', reload, storage)).toBe(false);
    expect(reload).not.toHaveBeenCalled();
    expect(storage.getItem(UI_RELOAD_FLAG)).toBeNull();
  });
});
