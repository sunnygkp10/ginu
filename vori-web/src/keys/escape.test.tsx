/**
 * Escape-to-close, characterised (keybindings P4a). Every surface below closed
 * on a window `keydown` listener reading `e.key`; they now subscribe to
 * `overlay.close`. These tests pin the behaviour the person sees: Escape closes
 * the surface, other keys do not, and a surface that is not open does nothing.
 * They were written against the old listeners and pass unchanged on the new
 * path; the "unbound" tests are the refusal side.
 */
import { act, fireEvent, screen } from '@testing-library/react';
import { createRef } from 'react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, beforeAll, beforeEach, describe, expect, test, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { renderWithProviders as render } from '../testUtils';
import { AnchoredPopover } from '../components/AnchoredPopover';
import { InfoPanel } from '../infopanel/InfoPanel';
import { Bell } from '../attention/Bell';
import { FullScreenOverlay } from '../scratchpad/FullScreenOverlay';
import { DeleteDialog } from '../screens/work/WorkScreen';
import { TasksScreen } from '../screens/tasks/TasksScreen';
import { useStage } from '../attention/stage';
import { useAgents } from '../store/slices';
import { useWiredStore } from '../store/wired';
import { dispatcher, installDispatcher } from './dispatch';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn(() => Promise.resolve({ files: 1, stage_files: 0, learned: 0, board_open: 0 })) } }));
vi.mock('../app/useBreakpoint', () => ({ useIsDesktop: () => true }));

const esc = () => fireEvent.keyDown(document.body, { key: 'Escape', code: 'Escape' });
const other = () => fireEvent.keyDown(document.body, { key: 'a', code: 'KeyA' });

beforeAll(() => { installDispatcher(); }); // main.tsx does this in the app
beforeEach(() => { dispatcher.applyOverrides(undefined); });
afterEach(() => { dispatcher.applyOverrides(undefined); });

describe('Escape closes', () => {
  test('the info panel', () => {
    const onClose = vi.fn();
    render(<InfoPanel open onClose={onClose} title="About" markdown="text" />);
    other(); expect(onClose).not.toHaveBeenCalled();
    esc(); expect(onClose).toHaveBeenCalledOnce();
  });
  test('the info panel with closeOnEscape off, and a closed one, ignore Escape', () => {
    const onClose = vi.fn();
    const { rerender } = render(<InfoPanel open onClose={onClose} title="About" markdown="t" closeOnEscape={false} />);
    esc();
    rerender(<InfoPanel open={false} onClose={onClose} title="About" markdown="t" />);
    esc();
    expect(onClose).not.toHaveBeenCalled();
  });
  test('the attention bell panel, only while it is open', () => {
    useStage.setState({ panelOpen: false });
    render(<MemoryRouter><Bell /></MemoryRouter>);
    esc(); expect(useStage.getState().panelOpen).toBe(false);
    act(() => useStage.setState({ panelOpen: true }));
    esc(); expect(useStage.getState().panelOpen).toBe(false);
  });
  test('the full-screen overlay', () => {
    const onClose = vi.fn();
    render(<FullScreenOverlay onClose={onClose}>body</FullScreenOverlay>);
    other(); expect(onClose).not.toHaveBeenCalled();
    esc(); expect(onClose).toHaveBeenCalledOnce();
  });
  test('an anchored popover reports the reason, only while open', () => {
    const onClose = vi.fn();
    const anchor = createRef<HTMLElement>();
    const { rerender } = render(<AnchoredPopover anchor={anchor} open onClose={onClose}>menu</AnchoredPopover>);
    esc(); expect(onClose).toHaveBeenCalledWith('escape');
    onClose.mockClear();
    rerender(<AnchoredPopover anchor={anchor} open={false} onClose={onClose}>menu</AnchoredPopover>);
    esc(); expect(onClose).not.toHaveBeenCalled();
  });
  test('the delete dialog, only while open', () => {
    const onClose = vi.fn();
    const { rerender } = render(<MemoryRouter><DeleteDialog open scope="projects/x" name="x" what="project" onClose={onClose} /></MemoryRouter>);
    esc(); expect(onClose).toHaveBeenCalled();
    onClose.mockClear();
    rerender(<MemoryRouter><DeleteDialog open={false} scope="projects/x" name="x" what="project" onClose={onClose} /></MemoryRouter>);
    esc(); expect(onClose).not.toHaveBeenCalled();
  });
  test('the task drawer clears ?task=, and Escape with no drawer open changes nothing', () => {
    useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
    const rec = { label: 'w1', title: 'Task one', task: 't', status: 'queued', executor: 'assistant', priority: 'normal', project: '', task_line_id: 'l1', due: '' } as unknown as AgentRecord;
    useAgents.getState().apply({ agents: { w1: rec }, scratchpad: {} }, 1);
    function Probe() { return <div data-testid="loc">{useLocation().search}</div>; }
    const { unmount } = render(<MemoryRouter initialEntries={['/tasks?task=w1']}><TasksScreen /><Probe /></MemoryRouter>);
    expect(screen.getByTestId('loc')).toHaveTextContent('task=w1');
    esc();
    expect(screen.getByTestId('loc')).not.toHaveTextContent('task=');
    unmount();
    render(<MemoryRouter initialEntries={['/tasks?tab=backlog']}><TasksScreen /><Probe /></MemoryRouter>);
    esc();
    expect(screen.getByTestId('loc')).toHaveTextContent('tab=backlog');
  });
});

describe('with overlay.close unbound the key does nothing (refusal side)', () => {
  test('an open info panel stays open', () => {
    const onClose = vi.fn();
    render(<InfoPanel open onClose={onClose} title="About" markdown="text" />);
    dispatcher.applyOverrides({ 'overlay.close': { [dispatcher.platform]: null } });
    // fixed rows refuse overrides, so the binding survives and Escape still closes
    esc();
    expect(onClose).toHaveBeenCalledOnce();
    // but a table with the action truly unbound closes nothing
    dispatcher.setBindings({ ...dispatcher.getBindings(), 'overlay.close': null });
    esc();
    expect(onClose).toHaveBeenCalledOnce();
  });
});

describe('only the topmost overlay closes', () => {
  test('an info panel opened over a popover takes the Escape; the next one closes the popover', () => {
    const popClose = vi.fn(); const panelClose = vi.fn();
    const anchor = createRef<HTMLElement>();
    const { rerender } = render(<>
      <AnchoredPopover anchor={anchor} open onClose={popClose}>menu</AnchoredPopover>
      <InfoPanel open={false} onClose={panelClose} title="About" markdown="t" />
    </>);
    rerender(<>
      <AnchoredPopover anchor={anchor} open onClose={popClose}>menu</AnchoredPopover>
      <InfoPanel open onClose={panelClose} title="About" markdown="t" />
    </>);
    esc();
    expect([popClose.mock.calls.length, panelClose.mock.calls.length]).toEqual([0, 1]);
    rerender(<>
      <AnchoredPopover anchor={anchor} open onClose={popClose}>menu</AnchoredPopover>
      <InfoPanel open={false} onClose={panelClose} title="About" markdown="t" />
    </>);
    esc();
    expect(popClose).toHaveBeenCalledWith('escape');
  });
});

describe('an inline editor keeps its own Escape', () => {
  test('Escape in a rename box that stops propagation cancels the rename, not the panel around it', () => {
    const onClose = vi.fn(); const cancel = vi.fn();
    render(<InfoPanel open onClose={onClose} title="About">
      <input aria-label="rename" onKeyDown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); cancel(); } }} />
    </InfoPanel>);
    fireEvent.keyDown(screen.getByLabelText('rename'), { key: 'Escape', code: 'Escape' });
    expect(cancel).toHaveBeenCalledOnce(); expect(onClose).not.toHaveBeenCalled();
  });
  test('a local handler that only preventDefaults also keeps the key', () => {
    const onClose = vi.fn();
    render(<InfoPanel open onClose={onClose} title="About">
      <input aria-label="rename" onKeyDown={(e) => { if (e.key === 'Escape') e.preventDefault(); }} />
    </InfoPanel>);
    fireEvent.keyDown(screen.getByLabelText('rename'), { key: 'Escape', code: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('a surface that is not open never swallows the key', () => {
  test('a closed bell and a task screen with no drawer leave Escape for the popover beneath', () => {
    useStage.setState({ panelOpen: false });
    const popClose = vi.fn();
    const anchor = createRef<HTMLElement>();
    render(<MemoryRouter initialEntries={['/tasks?tab=backlog']}>
      <AnchoredPopover anchor={anchor} open onClose={popClose}>menu</AnchoredPopover>
      <Bell />
      <TasksScreen />
    </MemoryRouter>);
    esc();
    expect(popClose).toHaveBeenCalledWith('escape');
  });
});
