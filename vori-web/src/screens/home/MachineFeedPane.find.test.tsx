/**
 * Find in the machine feed (search design §4.2): the header is now a fold
 * button and a find button side by side, the icon hides while the feed is
 * empty, and opening find unfolds a folded feed.
 */
import { fireEvent, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test } from 'vitest';
import { dispatcher } from '../../keys/dispatch';
import { useView } from '../../store/view';
import { renderWithProviders as render } from '../../testUtils';
import { MachineFeedPane } from './HomeScreen';
import type { MachineFeedData } from './MachineFeed';

const MOD = dispatcher.platform === 'mac' ? { metaKey: true } : { ctrlKey: true };

const data = (texts: string[]): MachineFeedData => ({
  lines: texts.map((text) => ({ kind: 'system' as const, text })),
  pause_at: 0,
});

function Pane({ texts, collapsed }: { texts: string[]; collapsed: boolean }) {
  return <MachineFeedPane machine={data(texts)} turnCount={0} collapsed={collapsed} onToggle={() => useView.setState({ machineFeedCollapsed: !collapsed })} />;
}

beforeEach(() => useView.setState({ machineFeedCollapsed: false }));
afterEach(() => useView.setState({ machineFeedCollapsed: true }));

describe('machine feed find', () => {
  test('the fold button still toggles and exposes aria-expanded, and the icon is not inside it', () => {
    render(<Pane texts={['one']} collapsed={false} />);
    const fold = screen.getByRole('button', { name: /^[▾▴] machine feed/ });
    expect(fold).toHaveAttribute('aria-expanded', 'true');
    const icon = screen.getByRole('button', { name: 'find in machine feed' });
    expect(fold.contains(icon)).toBe(false);
    expect(icon.closest('button[aria-expanded]')).not.toBe(fold);
  });

  test('an empty feed offers no find icon, and its key is left to the browser', () => {
    render(<Pane texts={[]} collapsed={false} />);
    expect(screen.queryByRole('button', { name: 'find in machine feed' })).toBeNull();
    const fold = screen.getByRole('button', { name: /^[▾▴] machine feed/ });
    expect(fireEvent.keyDown(fold, { code: 'KeyF', key: 'f', ...MOD })).toBe(true);
    expect(screen.queryByRole('search')).toBeNull();
  });

  test('counts matches in the rows and steps through them', () => {
    render(<Pane texts={['✔ [a] finished', '⟩ Read · notes.md', '✔ [b] finished']} collapsed={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'find in machine feed' }));
    const bar = screen.getByRole('search');
    fireEvent.change(within(bar).getByRole('textbox'), { target: { value: 'finished' } });
    expect(within(bar).getByText('1 / 2')).toBeInTheDocument();
    fireEvent.click(within(bar).getByRole('button', { name: 'next match' }));
    expect(within(bar).getByText('2 / 2')).toBeInTheDocument();
  });

  test('find while folded unfolds the feed', () => {
    useView.setState({ machineFeedCollapsed: true });
    const { rerender } = render(<Pane texts={['one two']} collapsed />);
    fireEvent.click(screen.getByRole('button', { name: 'find in machine feed' }));
    expect(useView.getState().machineFeedCollapsed).toBe(false);
    rerender(<Pane texts={['one two']} collapsed={false} />);
    expect(screen.getByRole('search')).toBeInTheDocument();
  });

  test('the registry key works with focus on the header', () => {
    render(<Pane texts={['one two']} collapsed={false} />);
    const fold = screen.getByRole('button', { name: /^[▾▴] machine feed/ });
    fold.focus();
    expect(fireEvent.keyDown(fold, { code: 'KeyF', key: 'f', ...MOD })).toBe(false);
    expect(screen.getByRole('search')).toBeInTheDocument();
  });

  test('a match in a truncated row expands that row', () => {
    render(<Pane texts={['short', 'a long tool path ending in needle']} collapsed={false} />);
    const rows = Array.from(document.querySelectorAll('button[aria-expanded]')).filter((b) => b.textContent?.includes('needle')) as HTMLElement[];
    const row = rows[0];
    Object.defineProperty(row, 'scrollWidth', { configurable: true, value: 400 });
    Object.defineProperty(row, 'clientWidth', { configurable: true, value: 100 });
    expect(row).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(screen.getByRole('button', { name: 'find in machine feed' }));
    fireEvent.change(within(screen.getByRole('search')).getByRole('textbox'), { target: { value: 'needle' } });
    expect(row).toHaveAttribute('aria-expanded', 'true');
  });
});
