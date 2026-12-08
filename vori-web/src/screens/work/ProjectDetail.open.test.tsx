/**
 * A search jump to a stage file: `/work/projects/<slug>?open=<stage>` (search
 * design §4.4). Redirects to the stage file page, refuses a stage that isn't
 * there, and clears the param.
 */
import { act, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import type { Component, WorkProject } from 'vori-types';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { connection } from '../../connection/connection';
import { useLive } from '../../store/live';
import { useAgents, useReview } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { renderWithProviders as render } from '../../testUtils';
import { ProjectDetail } from './ProjectDetail';
import { ScratchpadPush } from './WorkScreen';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const project = (): WorkProject => ({
  slug: 'retry', name: 'Retry delivery', product: '', status: 'active', problem: 'Deliver once.',
  stage: 'design', stage_label: 'design stage', updated_at: 100,
  stages: {
    research: { exists: true, state: 'accepted', fact: '', updated_at: 100 },
    requirements: { exists: false, state: 'not-started', fact: '', updated_at: 0 },
    design: { exists: true, state: 'drafted', fact: '', updated_at: 100 },
    tasks: { exists: false, state: 'not-started', fact: '', updated_at: 0 },
  },
  tasks: { open: 0, done: 0, board_open: 0, rows: [] }, learned: { total: 0, decisions: 0, conventions: 0 },
} as unknown as WorkProject);

function Location() { const l = useLocation(); return <output data-testid="loc">{l.pathname}{l.search}</output>; }
function mount(search: string, push: (o: Component) => void) {
  return render(
    <MemoryRouter initialEntries={[`/work/projects/retry${search}`]}>
      <ScratchpadPush.Provider value={push}><ProjectDetail p={project()} products={[]} active="" /></ScratchpadPush.Provider>
      <Location />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  useLive.setState({ toasts: [] } as never);
  useAgents.getState().apply({ agents: {}, scratchpad: {} }, 1);
  useReview.getState().apply({ active: {}, lease_paths: [], pending: [] }, 1);
  useWiredStore.getState().setFromHello({ projects: 1, agents: 1, review: 1 }, ['stage_review', 'note_edit', 'set_active']);
});

describe('?open=<stage>', () => {
  test('redirects to that stage file page', async () => {
    const push = vi.fn();
    mount('?open=design', push);
    await waitFor(() => expect(screen.getByTestId('loc')).toHaveTextContent(/^\/work\/projects\/retry\/files\/design$/));
    expect(push).not.toHaveBeenCalled();
  });

  test('a stage the project has not written is refused with a toast; nothing else opens', async () => {
    const push = vi.fn();
    mount('?open=tasks', push);
    await waitFor(() => expect(useLive.getState().toasts.map((t) => t.text)).toEqual(['Retry delivery has no tasks file.']));
    expect(push).not.toHaveBeenCalled();
    expect(connection.query).not.toHaveBeenCalled();
    expect(screen.getByTestId('loc')).toHaveTextContent(/^\/work\/projects\/retry$/);
  });

  test('a stage name that does not exist is refused too, and never read', async () => {
    const push = vi.fn();
    mount('?open=../../etc/passwd', push);
    await waitFor(() => expect(useLive.getState().toasts).toHaveLength(1));
    expect(connection.query).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
  });

  test('no param, no opening', () => {
    const push = vi.fn();
    mount('', push);
    act(() => undefined);
    expect(push).not.toHaveBeenCalled();
    expect(useLive.getState().toasts).toHaveLength(0);
  });
});
