import { beforeEach, describe, expect, it, vi } from 'vitest';
import { HELP_TARGETS, openHelpTarget } from './menu';
import { useFeedbackShell } from '../feedback/FeedbackModule';
import { useWiredStore } from '../store/wired';
import { useSession } from '../store/slices';
import { useTour } from '../tours/store';

const mockAct = vi.fn((..._a: unknown[]) => 'rid');
vi.mock('../connection/connection', () => ({ connection: { act: (...a: unknown[]) => mockAct(...a), query: vi.fn() } }));
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const wire = (acts: string[]) => useWiredStore.setState({ ready: true, acts: new Set(acts) } as never);

describe('native Help menu targets', () => {
  beforeEach(() => useFeedbackShell.setState({ open: false, mode: 'chooser' }));

  it('routes each target to its page', () => {
    const navigate = vi.fn();
    openHelpTarget('index', navigate);
    openHelpTarget('shortcuts', navigate);
    openHelpTarget('whats-new', navigate);
    expect(navigate.mock.calls.map((c) => c[0])).toEqual(['/help', '/settings/shortcuts', '/settings/updates']);
  });

  it('Report a Bug opens the bug form when feedback is wired, Help when it is not', () => {
    const navigate = vi.fn();
    wire(['feedback_excerpt', 'feedback_submit']);
    openHelpTarget('bug', navigate);
    expect(useFeedbackShell.getState()).toMatchObject({ open: true, mode: 'bug' });
    expect(navigate).not.toHaveBeenCalled();
    useFeedbackShell.setState({ open: false });
    wire([]);
    openHelpTarget('bug', navigate);
    expect(useFeedbackShell.getState().open).toBe(false);
    expect(navigate).toHaveBeenCalledWith('/help');
  });

  it('an unknown target goes nowhere rather than somewhere near', () => {
    const navigate = vi.fn();
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    openHelpTarget('tour-ish', navigate);
    expect(navigate).not.toHaveBeenCalled();
    expect(warn).toHaveBeenCalled();
  });

  it('the page knows exactly the targets the Rust menu emits', () => {
    const rust = readFileSync(join(__dirname, '../../../vori-desktop/src-tauri/src/menu.rs'), 'utf8');
    const table = rust.match(/pub const HELP_ITEMS[^=]*=\s*\[([\s\S]*?)\];/)![1];
    const targets = [...table.matchAll(/\(\s*\w+,\s*"[^"]*",\s*"([\w-]+)"\s*\)/g)].map((m) => m[1]);
    expect(targets).toEqual([...HELP_TARGETS]);
  });
});

describe('Take the Tour from the menu', () => {
  beforeEach(() => mockAct.mockClear());

  it('runs the first-run tour through the tour engine door', () => {
    useSession.setState((st) => ({ data: { ...st.data, tour: { offer: false } } }) as never);
    useTour.setState({ run: null } as never);
    const navigate = vi.fn();
    openHelpTarget('tour', navigate);
    expect(mockAct).toHaveBeenCalledTimes(1);
    expect(mockAct.mock.calls[0].slice(0, 2)).toEqual(['session_command', { name: 'tour', arg: 'first-run' }]);
    expect(navigate).not.toHaveBeenCalled();
  });

  it('opens Help instead when the engine has no tours', () => {
    useSession.setState((st) => ({ data: { ...st.data, tour: undefined } }) as never);
    const navigate = vi.fn();
    openHelpTarget('tour', navigate);
    expect(mockAct).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith('/help');
  });
});

