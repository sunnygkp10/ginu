/**
 * Driven without a backend — task 67's verbs don't exist on this branch,
 * so this is the codebase's established way to build a screen without one
 * (`RunHistory.test.tsx`, `ExportPicker.test.tsx`): the wired registry set
 * directly and the two real slice stores seeded with fixture data, the
 * same shape `vori/extensions/workflows.py`/`workflow_runner.py` produce.
 * Covers task 68's own two claims: the sort (anything waiting on the user
 * first, then most recently run) and the live strip's honesty (a `waiting`
 * run is never counted as `running`, and a strip with nothing running or
 * waiting-on-them doesn't render at all).
 */
import { screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import type { ExtActivitySlice, ExtensionsSlice } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { useExtActivity, useExtensions } from '../../store/slices';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';
import type { WorkflowExtensionRow, WorkflowRunActivity } from './types';

const mockQuery = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: { query: (...args: unknown[]) => mockQuery(...args) },
}));

const { WorkflowsList } = await import('./WorkflowsList');

function row(overrides: Partial<WorkflowExtensionRow>): WorkflowExtensionRow {
  return {
    kind: 'workflow', slug: 'x', name: 'x', use_when: 'a use-when', enabled: true,
    products: [], system: false, source: null, modified: null,
    update_available: false, auto_update: 'inherit', updated_at: 0,
    description: '', trigger: null, step_count: 1,
    ...overrides,
  };
}

function activity(overrides: Partial<WorkflowRunActivity>): WorkflowRunActivity {
  return {
    run_id: 'x@1', workflow: 'x', name: 'x', status: 'running', by: 'voice',
    step: 'step-1', step_index: 0, step_count: 1, started_at: 0, updated_at: 0,
    message: '', error: '', armed: [], older_version: false,
    ...overrides,
  };
}

function seed(workflows: WorkflowExtensionRow[], runs: WorkflowRunActivity[]) {
  const extensions: ExtensionsSlice = {
    agents: [], skills: [], triggers: [], integrations: [], workflows, surfaces: [],
    vocabulary: {}, packs: [], counts: {}, policy: {},
  };
  const extActivity: ExtActivitySlice = {
    triggers: [], runs: runs as unknown as Record<string, unknown>[],
    awaiting: {}, pending_install: {}, probing: [], hooks_wired: false,
  };
  useExtensions.getState().apply(extensions, 1);
  useExtActivity.getState().apply(extActivity, 1);
}

beforeEach(() => {
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello(
    { extensions: 1, ext_activity: 1 }, [], [], undefined, ['ext.runs'],
  );
  mockQuery.mockReset().mockResolvedValue({ runs: [] });
});

describe('WorkflowsList sort', () => {
  test('a checkpoint run outranks a more recently updated running one', async () => {
    seed(
      [
        row({ slug: 'release-notes', name: 'Release notes', updated_at: 900 }),
        row({ slug: 'triage', name: 'Triage', updated_at: 100 }),
      ],
      [
        activity({ run_id: 'release-notes@1', workflow: 'release-notes', status: 'running', updated_at: 800 }),
        activity({ run_id: 'triage@1', workflow: 'triage', status: 'checkpoint', updated_at: 200 }),
      ],
    );
    render(<MemoryRouter><WorkflowsList /></MemoryRouter>);

    const names = await screen.findAllByText(/Release notes|Triage/);
    expect(names.map((n) => n.textContent)).toEqual(['Triage', 'Release notes']);
  });

  test('with no live run, the more recently used workflow sorts first', async () => {
    seed(
      [
        row({ slug: 'old', name: 'Old one', updated_at: 100, last_used_at: 100 }),
        row({ slug: 'new', name: 'New one', updated_at: 900, last_used_at: 900 }),
      ],
      [],
    );
    render(<MemoryRouter><WorkflowsList /></MemoryRouter>);

    const names = await screen.findAllByText(/Old one|New one/);
    expect(names.map((n) => n.textContent)).toEqual(['New one', 'Old one']);
  });
});

describe('WorkflowsList live strip honesty', () => {
  test('counts running and waiting-on-you separately, never conflating them', async () => {
    seed(
      [row({ slug: 'a', name: 'a' }), row({ slug: 'b', name: 'b' })],
      [
        activity({ run_id: 'a@1', workflow: 'a', status: 'running' }),
        activity({ run_id: 'b@1', workflow: 'b', status: 'checkpoint' }),
      ],
    );
    render(<MemoryRouter><WorkflowsList /></MemoryRouter>);

    expect(await screen.findByText('1 running · 1 waiting on you')).toBeInTheDocument();
  });

  test('a plain `waiting` run is never counted as running, and the strip stays silent when it is all there is', async () => {
    seed(
      [row({ slug: 'digest', name: 'digest' })],
      [activity({ run_id: 'digest@1', workflow: 'digest', status: 'waiting' })],
    );
    render(<MemoryRouter><WorkflowsList /></MemoryRouter>);

    await screen.findByText('digest');
    expect(screen.queryByText(/running/)).not.toBeInTheDocument();
    expect(screen.queryByText(/waiting on you/)).not.toBeInTheDocument();
  });

  test('no strip at all when nothing has ever run', async () => {
    seed([row({ slug: 'a', name: 'a' })], []);
    render(<MemoryRouter><WorkflowsList /></MemoryRouter>);

    await screen.findByText('a');
    expect(screen.queryByText(/running|waiting on you/)).not.toBeInTheDocument();
  });
});
