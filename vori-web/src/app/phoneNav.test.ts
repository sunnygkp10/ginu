import { afterEach, describe, expect, test, vi } from 'vitest';
import { goBack } from './phoneNav';

const run = (pathname: string) => {
  const navigate = vi.fn();
  const did = goBack(navigate as never, pathname);
  return { navigate, did };
};
const setIdx = (idx: number | undefined) =>
  window.history.replaceState(idx === undefined ? null : { idx }, '');
afterEach(() => setIdx(undefined));

describe('goBack', () => {
  test('Home does nothing and says so (the OS then backgrounds the app on Android)', () => {
    const { navigate, did } = run('/');
    expect(did).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
  });

  test.each(['/live', '/library', '/more'])('tab root %s goes Home, replacing', (path) => {
    const { navigate, did } = run(path);
    expect(did).toBe(true);
    expect(navigate).toHaveBeenCalledWith('/', { replace: true });
  });

  test.each([
    ['/agents', '/live'], ['/agents/abc', '/agents'], ['/tasks', '/live'], ['/shell', '/live'],
    ['/shell/a+b', '/shell'], ['/work/projects', '/library'], ['/work/projects/x', '/work/projects'],
    ['/memory', '/library'], ['/settings', '/more'], ['/settings/voice', '/settings'],
    ['/extensions', '/settings'], ['/extensions/skills', '/settings'], ['/help', '/more'],
    ['/help/some-article', '/help'],
  ])('inner page %s pushes back to its parent %s', (path, parent) => {
    const { navigate, did } = run(path);
    expect(did).toBe(true);
    expect(navigate).toHaveBeenCalledWith(parent);
  });

  test('/attention goes to the previous entry when this app made one', () => {
    setIdx(2);
    const { navigate, did } = run('/attention');
    expect(did).toBe(true);
    expect(navigate).toHaveBeenCalledWith(-1);
  });

  test.each([0, undefined])('/attention with no earlier entry (idx %s) goes Home', (idx) => {
    setIdx(idx);
    const { navigate, did } = run('/attention');
    expect(did).toBe(true);
    expect(navigate).toHaveBeenCalledWith('/', { replace: true });
  });

  test('a path outside the shell has nowhere to go back to', () => {
    const { navigate, did } = run('/gate');
    expect(did).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
  });
});
