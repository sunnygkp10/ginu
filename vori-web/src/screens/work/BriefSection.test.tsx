import { beforeEach, expect, test, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import type { WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useWiredStore } from '../../store/wired';
import { BriefSection } from './BriefSection';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
const p = { slug: 'retry', name: 'Retry', problem: 'Old brief.' } as WorkProject;
beforeEach(() => {
  vi.clearAllMocks();
  useWiredStore.getState().setFromHello({ projects: 1 }, ['project_edit', 'note_edit']);
});

test('Edit swaps the brief for a textarea and Save sends project_edit with the problem', () => {
  vi.mocked(connection.act).mockImplementation(((_n: string, _p: unknown, cb?: (ok: boolean, why: string, d: unknown) => void) => { cb?.(true, '', undefined); return ''; }) as never);
  render(<BriefSection p={p} />);
  fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
  const box = screen.getByRole('textbox', { name: 'Brief text' });
  expect(box).toHaveValue('Old brief.');
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  fireEvent.change(box, { target: { value: '  New brief.  ' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(connection.act).toHaveBeenCalledWith('project_edit', { slug: 'retry', problem: 'New brief.' }, expect.any(Function));
  expect(screen.queryByRole('textbox', { name: 'Brief text' })).not.toBeInTheDocument();
});

test('Cancel leaves it unsent; a refusal stays in the editor', () => {
  vi.mocked(connection.act).mockImplementation(((_n: string, _p: unknown, cb?: (ok: boolean, why: string, d: unknown) => void) => { cb?.(false, 'Note is leased', undefined); return ''; }) as never);
  render(<BriefSection p={p} />);
  fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
  fireEvent.change(screen.getByRole('textbox', { name: 'Brief text' }), { target: { value: 'x' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(screen.getByRole('alert')).toHaveTextContent('Note is leased');
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
});

test('the brief no longer jumps into the whole-note review editor', () => {
  render(<BriefSection p={p} />);
  fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
  expect(connection.act).not.toHaveBeenCalledWith('note_edit', expect.anything(), expect.anything());
});
