/**
 * A3: AgentCard used to compose its terminal from two sources that both
 * carried a freshly spawned agent's first lines — the server's own
 * last-3-lines snapshot (`rec.tail`, refreshed on every record save) and
 * every line streamed live since the page loaded (`streamTail`). Both are
 * fed by the same publisher, so the moment `rec.tail` caught up with what
 * had already streamed, those lines appeared in the composed array twice.
 * Term only ever appends by count and never shrinks once mounted, so the
 * composed array is exactly what ends up on screen — asserting on it is
 * asserting on what the user sees.
 *
 * A4: a failed (or missing-ack) archive fetch used to leave the Archive
 * tab (`archived_list`) and the agent-log overlay (`archived_get`, one
 * record by id — design remote-state-transport §6.3) on "loading" forever,
 * with the failure eaten by the ack handler before connection.ts's own
 * toast could fire. Both surfaces now reach a visible, retryable error
 * state.
 */
import { useState } from 'react';
import { act, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';

const mockAct = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: {
    act: (...args: unknown[]) => mockAct(...args),
    query: vi.fn(),
  },
}));

vi.mock('../../terminal/Term', () => ({
  Term: ({ lines }: { lines: string[] }) => (
    <ul data-testid="term-lines">{lines.map((l, i) => <li key={i}>{l}</li>)}</ul>
  ),
}));

const { AgentCard, LogPanel } = await import('./AgentsScreen');

function makeRecord(overrides: Partial<AgentRecord> = {}): AgentRecord {
  return {
    label: 'demo', status: 'running', task: '', result: '', tail: [],
    session_id: '', schema_version: 1, pid: 0, base_branch: '', base_commit: '',
    branch: '', head_commit: '', dirty_files: 0, commits: 0, harvest_note: '',
    transcript_path: '', worktree_path: '', spawned_at: 0, updated_at: 0,
    blocked_since: 0, question: '', dependents: 0, irreversible_pending: false,
    summary: '', tool_uses: 0, model: '', role: 'worker', narrate: false,
    ...overrides,
  };
}

beforeEach(() => {
  useLive.setState({ tails: {} });
  mockAct.mockReset();
});

describe('A3 — a freshly spawned agent never shows its own first lines twice', () => {
  test('lines streamed live are not repeated once the record tail catches up', () => {
    function Harness() {
      const [rec, setRec] = useState(makeRecord());
      return (
        <div>
          <button onClick={() => useLive.getState().pushTail('demo', 'line-A')}>stream-A</button>
          <button onClick={() => setRec(makeRecord({ tail: ['line-A'] }))}>save-A</button>
          <button onClick={() => useLive.getState().pushTail('demo', 'line-B')}>stream-B</button>
          <button onClick={() => setRec(makeRecord({ tail: ['line-A', 'line-B'] }))}>save-B</button>
          <AgentCard rec={rec} focused={false} />
        </div>
      );
    }
    render(<MemoryRouter><Harness /></MemoryRouter>);

    // The exact race the bug lived on: a live line arrives, then the
    // record's own tail is written to disk carrying the same line.
    act(() => screen.getByText('stream-A').click());
    act(() => screen.getByText('save-A').click());
    act(() => screen.getByText('stream-B').click());
    act(() => screen.getByText('save-B').click());

    const rendered = screen.getByTestId('term-lines').textContent;
    expect(rendered).toBe('line-Aline-B');
  });

  test('history from before this browser started watching is still shown once', () => {
    // A page that loads after the agent already produced lines: rec.tail
    // supplies genuine pre-load history, and it must not be dropped.
    const rec = makeRecord({ tail: ['old-1', 'old-2', 'old-3'] });
    render(<MemoryRouter><AgentCard rec={rec} focused={false} /></MemoryRouter>);
    expect(screen.getByTestId('term-lines').textContent).toBe('old-1old-2old-3');
  });
});

describe('A4 — a failed archive fetch reaches a visible, retryable state', () => {
  beforeEach(() => {
    useWiredStore.setState({ ready: true, acts: new Set(['archived_get']) });
  });

  test('LogPanel-hosting overlay: an ack refusal shows the reason, not a permanent spinner', async () => {
    const { GlobalOverlays } = await import('../../app/overlays');
    const { useOverlay } = await import('../../store/overlays');

    mockAct.mockImplementation(
      (_name: string, _p: unknown, cb?: (ok: boolean, why: string, data?: unknown) => void) => {
        cb?.(false, 'archive read refused');
      },
    );

    render(<MemoryRouter><GlobalOverlays /></MemoryRouter>);
    act(() => useOverlay.getState().openLog('demo@123'));

    expect(await screen.findByText('archive read refused')).toBeTruthy();
    expect(screen.getByText('retry ›')).toBeTruthy();
    expect(screen.queryByText('loading…')).toBeNull();
  });

  test('LogPanel-hosting overlay: a run id absent from the archive says so, not "loading" forever', async () => {
    const { GlobalOverlays } = await import('../../app/overlays');
    const { useOverlay } = await import('../../store/overlays');

    mockAct.mockImplementation(
      (_name: string, _p: unknown, cb?: (ok: boolean, why: string, data?: unknown) => void) => {
        cb?.(false, 'not found');
      },
    );

    render(<MemoryRouter><GlobalOverlays /></MemoryRouter>);
    act(() => useOverlay.getState().openLog('gone@123'));

    expect(await screen.findByText('that run is gone')).toBeTruthy();
    expect(screen.queryByText('loading…')).toBeNull();
  });

  test('the agent log opens in the Large modal at full height, with the log filling and scrolling in its body', async () => {
    const { GlobalOverlays } = await import('../../app/overlays');
    const { useOverlay } = await import('../../store/overlays');
    mockAct.mockImplementation(
      (_name: string, _p: unknown, cb?: (ok: boolean, why: string, data?: unknown) => void) => {
        cb?.(true, '', { label: 'demo', title: 'Demo run', role: 'worker', result: 'did it', tail: Array.from({ length: 200 }, (_, i) => `line ${i}`) });
      },
    );
    render(<MemoryRouter><GlobalOverlays /></MemoryRouter>);
    act(() => useOverlay.getState().openLog('demo@1'));
    const box = await screen.findByRole('dialog', { name: 'Demo run' });
    expect(box.className).toContain('max-w-[880px]');      // Large
    expect(box.className).toContain('md:h-[85vh]');        // not sized to a short log
    const body = box.querySelector('[data-dialog-zone="body"]') as HTMLElement;
    expect(body.className).toContain('overflow-y-auto');
    expect(body.querySelector('pre')!.className).toContain('whitespace-pre-wrap');
  });

  test('LogPanel itself is honest about a summary-only archive (no aspirational log claim)', () => {
    render(
      <MemoryRouter>
        <LogPanel
          run={{ label: 'demo', title: 'demo', role: 'worker', result: 'did the thing', tail: [] }}
          onClose={() => {}}
        />
      </MemoryRouter>,
    );
    expect(screen.getByText(/this server keeps only the run's summary/)).toBeTruthy();
  });
});
