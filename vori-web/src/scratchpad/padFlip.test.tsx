/** The pad's sun button must change what is on screen in BOTH directions:
 *  from a dark app it reads light, from a light app it reads dark. Before,
 *  the scope was always Light, so on a light app one click did nothing. */
import { describe, expect, test } from 'vitest';
import { render } from '@testing-library/react';
import { act } from 'react';
import { useView } from '../store/view';
import { PadScope } from './padEngage';

const set = (p: Parameters<ReturnType<typeof useView.getState>['set']>[0]) => act(() => useView.getState().set(p));
const painted = () => {
  const { container } = render(<PadScope data-testid="pad">x</PadScope>);
  return (container.querySelector('[data-testid="pad"]') as HTMLElement).dataset.theme;
};

describe('pad sun button flips the visible theme', () => {
  test.each([
    ['dark-iris', 'light-iris'],
    ['light-iris', 'dark-iris'],
    ['light-rose', 'dark-rose'],
    ['dark-rose', 'light-rose'],
  ] as const)('app %s, pad flipped -> %s', (theme, expected) => {
    set({ theme, padLight: true });
    expect(painted()).toBe(expected);
  });

  test('also when the app is light by following the OS', () => {
    set({ theme: 'system:iris' as never, padLight: true });
    const app = useView.getState().resolvedTheme;
    const shown = painted();
    expect(shown?.split('-')[0]).not.toBe(app.split('-')[0]);
  });
});
