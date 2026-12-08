/**
 * The scratchpad's close control at phone width (padclose): on
 * the phone it must render as the 44×44 tap target on every content type —
 * the agent pane used to let a long worktree path squeeze it off the sheet's
 * overflow-hidden edge — and it must actually close.
 */
import { fireEvent, screen } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useAgents } from '../store/slices';

// below md: `useIsDesktop` reads this once at import, so stub it first
window.matchMedia = ((query: string) => ({
  matches: false, media: query, onchange: null,
  addEventListener: () => {}, removeEventListener: () => {},
  addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
})) as unknown as typeof window.matchMedia;

vi.mock('../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn() },
}));

const { Scratchpad } = await import('./Scratchpad');

function expectPhoneTarget(btn: HTMLElement) {
  expect(btn.className).toContain('h-11');
  expect(btn.className).toContain('w-11');
  expect(btn.className).toContain('bg-hover-raised');
  expect(btn.className).toContain('border-line');
  expect(btn.className).toContain('text-fg');
  expect(btn.className).not.toContain('text-fg-faint');
}

describe('scratchpad close control at phone width', () => {
  test('agent pane: a long worktree path cannot crowd it out, and it closes', () => {
    useAgents.getState().apply({
      agents: {
        'tests-port': {
          label: 'tests-port', status: 'running',
          worktree_path: '/Users/someone/.vori/worktrees/' + 'very-long-segment-'.repeat(8),
          base_branch: 'main',
        },
      },
      scratchpad: {},
    } as never, 1);
    const onClose = vi.fn();
    render(<Scratchpad occupant={{ kind: 'agent', label: 'tests-port' } as never} onClose={onClose} />);
    const btn = screen.getByRole('button', { name: 'close the scratchpad' });
    expectPhoneTarget(btn);
    expect(btn.parentElement?.className).toContain('shrink-0');
    fireEvent.click(btn);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  test('agent pane: the header is one truncating line, the path only in a tooltip', () => {
    const path = '/Users/someone/.vori/worktrees/macrebuild2';
    useAgents.getState().apply({
      agents: { macrebuild2: { label: 'macrebuild2', status: 'running', worktree_path: path, base_branch: 'task/release04' } },
      scratchpad: {},
    } as never, 1);
    render(<Scratchpad occupant={{ kind: 'agent', label: 'macrebuild2' } as never} onClose={vi.fn()} />);
    const name = screen.getByText('agent · macrebuild2');
    expect(name).toHaveClass('truncate', 'min-w-0');
    expect(document.body).not.toHaveTextContent(path);
    expect(document.body).not.toHaveTextContent('task/release04');
  });

  test('component pane (markdown): renders the tap target and closes', () => {
    const onClose = vi.fn();
    render(
      <Scratchpad
        occupant={{ kind: 'component', obj: { type: 'markdown', text: '# hello' } } as never}
        onClose={onClose}
      />,
    );
    const btn = screen.getByRole('button', { name: 'close the scratchpad' });
    expectPhoneTarget(btn);
    fireEvent.click(btn);
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
