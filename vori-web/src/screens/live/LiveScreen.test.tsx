import { beforeEach, expect, test, vi } from 'vitest';
import { act, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { AgentRecord, ShellRow } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useAgents, useShells } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { LiveScreen } from './LiveScreen';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const bp = vi.hoisted(() => ({ desktop: false }));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => bp.desktop }));

const nowS = () => Date.now() / 1000;
const rec = (changes: Partial<AgentRecord>): AgentRecord => ({
  label: 'a', title: '', task: 't', status: 'running', executor: 'assistant',
  project_slug: '', platform: 'claude', model: 'opus', role: 'lead',
  spawned_at: nowS() - 14 * 60 - 30, updated_at: nowS(), ...changes,
}) as AgentRecord;
const shell = (changes: Partial<ShellRow>): ShellRow => ({
  id: 's1', name: 'zsh', group: '', cwd: '~/code', cmd: 'zsh', status: 'alive',
  state: 'running', attached_by: [], ...changes,
}) as ShellRow;

const putAgents = (list: AgentRecord[]) => act(() => {
  useAgents.getState().apply({ agents: Object.fromEntries(list.map((r) => [r.label, r])), scratchpad: {} }, 1);
});
const putShells = (list: ShellRow[]) => act(() => {
  useShells.getState().apply({ shells: list, groups: [], tmux: { present: true, version: '', hint: '' } }, 1);
});
const card = (name: string) => document.querySelector(`[data-hub-card="${name}"]`) as HTMLElement;
const view = () => render(<MemoryRouter><LiveScreen /></MemoryRouter>);

beforeEach(() => {
  vi.clearAllMocks();
  bp.desktop = false;
  useWiredStore.setState({ ready: false, slices: new Set() });
  useAgents.setState({ version: -1, gap: false });
  useShells.setState({ version: -1, gap: false });
  useWiredStore.getState().setFromHello({ agents: 1, shells: 1 }, ['archived_list']);
  vi.mocked(connection.act).mockImplementation((name, _p, cb) => {
    if (name === 'archived_list') cb?.(true, '', { total: 14 });
    return '';
  });
});

test('cards whose slices have not arrived load; no number is drawn', () => {
  view();
  for (const n of ['Agents', 'Tasks', 'Shell']) {
    expect(screen.getByRole('status', { name: `Loading ${n}` })).toBeTruthy();
  }
  expect(document.querySelectorAll('[data-hub-number]').length).toBe(0);
});

test('a slice that is catching up (gap) goes back to loading', () => {
  view();
  putAgents([rec({ label: 'x' })]);
  expect(document.querySelectorAll('[data-hub-number]').length).toBe(2);
  act(() => useAgents.getState().setGap(true));
  expect(screen.getByRole('status', { name: 'Loading Agents' })).toBeTruthy();
  expect(screen.getByRole('status', { name: 'Loading Tasks' })).toBeTruthy();
});

test('Agents: running count with no archive number, a line per running agent', () => {
  view();
  putAgents([
    rec({ label: 'mobilenav2' }),
    rec({ label: 'sitetests', platform: 'codex', model: 'gpt', role: 'worker', spawned_at: nowS() - 6 * 60 }),
    rec({ label: 'old', status: 'done' }),
  ]);
  const c = card('agents');
  expect(c.getAttribute('href')).toBe('/agents');
  expect(within(c).getByText('2').tagName).toBe('B');
  expect(c.textContent).toContain('running');
  expect(c.textContent).not.toMatch(/archive|14\b/);
  expect(c.textContent).toContain('mobilenav2 · Claude · opus · lead');
  expect(c.textContent).toContain('sitetests · Codex · gpt · worker');
  expect(c.textContent).not.toContain('old');
  expect(c.textContent).toContain('14m');
});

test('Tasks: needs-you is the blocked count, the blocked one is listed first, edge shown', () => {
  view();
  putAgents([
    rec({ label: 'r1' }),
    rec({ label: 'b1', title: 'Sitetests', status: 'blocked' }),
    rec({ label: 'q1', status: 'queued' }),
    rec({ label: 'q2', status: 'queued' }),
    rec({ label: 'q3', status: 'queued', project_slug: 'bound' }),
    rec({ label: 'd1', status: 'finished', terminal_at: nowS() - 60 }),
    rec({ label: 'd2', status: 'finished', terminal_at: nowS() - 3 * 86400 }),
  ]);
  const c = card('tasks');
  expect(c.getAttribute('href')).toBe('/tasks');
  expect(c.hasAttribute('data-accent')).toBe(true);
  expect(c.querySelector('[data-hub-number]')!.textContent).toBe('1');
  const lines = c.querySelectorAll('[data-hub-line]');
  expect(lines[0].textContent).toContain('Sitetests — blocked on a question');
  expect(lines[1].textContent).toBe('1 running · 2 next up · 1 done');
});

test('Tasks: nothing blocked means no accent edge and a real zero', () => {
  view();
  putAgents([rec({ label: 'r1' })]);
  const c = card('tasks');
  expect(c.hasAttribute('data-accent')).toBe(false);
  expect(c.querySelector('[data-hub-number]')!.textContent).toBe('0');
});

test('empty states say so in one faint line', () => {
  view();
  putAgents([]);
  putShells([]);
  expect(card('agents').textContent).toContain('No agents running');
  expect(card('tasks').textContent).toContain('No tasks on the board');
  expect(card('shell').textContent).toContain('No shells open');
});

test('Shell: running shells only, with name, folder and busy/idle', () => {
  view();
  putAgents([]);
  putShells([
    shell({ id: '1', name: 'zsh', path: '~/code/ginu' }),
    shell({ id: '2', name: 'build', cmd: 'pnpm', path: '~/code/x' }),
    shell({ id: '3', name: 'gone', state: 'stopped', status: 'dead' }),
  ]);
  const c = card('shell');
  expect(c.getAttribute('href')).toBe('/shell');
  expect(c.querySelector('[data-hub-number]')!.textContent).toBe('2');
  expect(c.textContent).toContain('shells open');
  expect(c.textContent).toContain('zsh ~/code/ginu');
  expect(c.textContent).toContain('idle');
  expect(c.textContent).toContain('busy');
  expect(c.textContent).not.toContain('gone');
});

test('a server that does not serve the slice says so instead of loading forever', () => {
  useWiredStore.setState({ ready: true, slices: new Set() });
  view();
  expect(card('shell').textContent).toContain('not available here');
  expect(screen.queryByRole('status', { name: 'Loading Shell' })).toBeNull();
});

test('desktop is redirected, not drawn', () => {
  bp.desktop = true;
  view();
  expect(document.querySelector('[data-hub-card]')).toBeNull();
});
