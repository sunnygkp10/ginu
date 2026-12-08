/**
 * NavSplit's frame contract (NavSplit.tsx's own doc comment, lines 31-37):
 * `useNavSplitFrame()` hands width/collapsed/`expandTo` down to whatever's
 * rendered as `nav`, and null everywhere else — that null is part of the
 * contract, not an absence of one, so a consumer outside the `nav` slot
 * must be able to tell it has no frame rather than silently rendering as
 * if it did.
 *
 * `expandTo(min)` (NavSplit.tsx:178) is one line —
 * `if ((collapsed ? 0 : width) < min) commit(min)` — with three behaviours
 * worth pinning separately: collapsed reads as width zero (always expands),
 * an already-wide column never narrows, and an exactly-equal width is a
 * no-op. `commit` itself clamps to the component's own `max`, so asking
 * for more than `max` still only ever lands at `max` — read off `commit`
 * (NavSplit.tsx:116), not assumed.
 */
import { afterEach, describe, expect, test } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { renderWithProviders as render } from '../testUtils';
import { NavSplit, useNavSplitFrame } from './NavSplit';

afterEach(() => {
  localStorage.clear();
});

function Probe({ mins = [] }: { mins?: number[] }) {
  const frame = useNavSplitFrame();
  return (
    <div>
      <span data-testid="width">{frame ? frame.width : 'null'}</span>
      <span data-testid="collapsed">{frame ? String(frame.collapsed) : 'null'}</span>
      {frame && <button onClick={frame.toggle}>toggle-frame</button>}
      {frame && mins.map((min) => (
        <button key={min} onClick={() => frame.expandTo(min)}>{`expand-${min}`}</button>
      ))}
    </div>
  );
}

describe('useNavSplitFrame — the null case is part of the contract', () => {
  test('outside any NavSplit, there is no frame at all', () => {
    render(<Probe />);
    expect(screen.getByTestId('width')).toHaveTextContent('null');
    expect(screen.getByTestId('collapsed')).toHaveTextContent('null');
  });

  test('content toolbars share the same frame as the navigation', () => {
    render(
      <NavSplit surface="probe-children" nav={<div>real nav</div>}>
        <Probe />
      </NavSplit>,
    );
    expect(screen.getByTestId('width')).toHaveTextContent('220');
    expect(screen.getByTestId('collapsed')).toHaveTextContent('false');
    fireEvent.click(screen.getByText('toggle-frame'));
    expect(screen.getByTestId('collapsed')).toHaveTextContent('true');
    expect(JSON.parse(localStorage.getItem('vori.navsplit.probe-children') ?? '{}')).toEqual({ w: 220, collapsed: true });
  });

  test('in the nav slot, the frame carries the live width and collapsed state', () => {
    render(
      <NavSplit surface="probe-nav" nav={<Probe />} defaultWidth={220}>
        <div>content</div>
      </NavSplit>,
    );
    expect(screen.getByTestId('width')).toHaveTextContent('220');
    expect(screen.getByTestId('collapsed')).toHaveTextContent('false');
  });
});

describe('expandTo(min) — three behaviours in one conditional', () => {
  test('collapsed is treated as width zero, so expandTo always expands it', () => {
    localStorage.setItem('vori.navsplit.probe-collapsed', JSON.stringify({ w: 400, collapsed: true }));
    render(
      // the collapsed rail replaces the nav, so the probe rides in the content slot
      <NavSplit surface="probe-collapsed" nav={<div>nav</div>} min={160} max={420}>
        <Probe mins={[200]} />
      </NavSplit>,
    );
    // collapsed at mount: width reads 0 even though the stored width was 400
    expect(screen.getByTestId('width')).toHaveTextContent('0');
    expect(screen.getByTestId('collapsed')).toHaveTextContent('true');

    fireEvent.click(screen.getByText('expand-200'));

    expect(screen.getByTestId('collapsed')).toHaveTextContent('false');
    expect(screen.getByTestId('width')).toHaveTextContent('200');
  });

  test('an already-wide-enough column is not narrowed', () => {
    render(
      <NavSplit surface="probe-wide" nav={<Probe mins={[200]} />} defaultWidth={280} min={160} max={420}>
        <div>content</div>
      </NavSplit>,
    );
    expect(screen.getByTestId('width')).toHaveTextContent('280');

    fireEvent.click(screen.getByText('expand-200'));

    // 280 is already >= 200 — expandTo only ever grows, never shrinks
    expect(screen.getByTestId('width')).toHaveTextContent('280');
  });

  test('an exactly-equal width does nothing (< , not <=)', () => {
    render(
      <NavSplit surface="probe-equal" nav={<Probe mins={[220]} />} defaultWidth={220} min={160} max={420}>
        <div>content</div>
      </NavSplit>,
    );
    expect(screen.getByTestId('width')).toHaveTextContent('220');
    // Nothing has committed yet, so NavSplit's key does not exist: mounting
    // only READS storage (`readStored`), and `commit` is its only writer.
    expect(localStorage.getItem('vori.navsplit.probe-equal')).toBeNull();

    fireEvent.click(screen.getByText('expand-220'));

    expect(screen.getByTestId('width')).toHaveTextContent('220');
    // The width alone cannot tell a no-op from a redundant `commit(220)` —
    // both land on 220. The absence of the key is what distinguishes them,
    // and it is what makes this test about `<` rather than `<=` at all.
    expect(localStorage.getItem('vori.navsplit.probe-equal')).toBeNull();
  });

  test('asking for more than max still only lands at max — commit clamps first', () => {
    render(
      <NavSplit surface="probe-overmax" nav={<Probe mins={[500]} />} defaultWidth={220} min={160} max={420}>
        <div>content</div>
      </NavSplit>,
    );
    expect(screen.getByTestId('width')).toHaveTextContent('220');

    fireEvent.click(screen.getByText('expand-500'));

    // commit() clamps to `max` (420) before anything else runs — expandTo
    // never actually reaches the 500 it was asked for
    expect(screen.getByTestId('width')).toHaveTextContent('420');
  });
});
