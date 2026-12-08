import { afterEach, expect, test, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import type { WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { ProjectDetail } from './ProjectDetail';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

afterEach(() => vi.restoreAllMocks());

test('project detail renders without duplicate sibling React keys', () => {
  const err = vi.spyOn(console, 'error').mockImplementation(() => {});
  const p = {
    slug: 'workspace-boundaries', name: 'Workspace boundaries', product: '', status: 'active',
    problem: 'x', stage: 'tasks', stage_label: 'tasks stage', updated_at: 1,
    stages: {
      research: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
      requirements: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
      design: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
      tasks: { exists: true, state: 'drafted', fact: '', updated_at: 1 },
    },
    tasks: { open: 0, done: 0, board_open: 0, rows: [] },
    learned: { total: 0, decisions: 0, conventions: 0 },
  } as WorkProject;
  render(<MemoryRouter><ProjectDetail p={p} products={[]} active="" /></MemoryRouter>);
  const keyWarnings = err.mock.calls.filter((c) => String(c[0]).includes('same key'));
  expect(keyWarnings).toEqual([]);
});
