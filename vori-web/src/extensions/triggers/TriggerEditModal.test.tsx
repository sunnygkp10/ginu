/**
 * The New-trigger form (workflow redesign plan §4.5, T1), driven without a
 * backend: `connection.act` is mocked so what the form puts on the wire is
 * inspectable. The claim is that every "when" and every "do" sends the
 * `fields` the shared fixture marks valid (`createPayloads.json`, which the
 * server's validator checks in `scripts/test_trigger_create_payloads.py`),
 * that a trigger is created off unless ticked, and that the server's refusal
 * shows in the footer in its own words.
 */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useLive } from '../../store/live';
import { useExtensions, useProjects } from '../../store/slices';
import { useWiredStore } from '../../store/wired';

const mockAct = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: { act: (...args: unknown[]) => mockAct(...args), query: vi.fn() },
}));

const { TriggerEditModal } = await import('./TriggerEditModal');

function fields(): Record<string, unknown> {
  expect(mockAct).toHaveBeenCalledTimes(1);
  const [act, params] = mockAct.mock.calls[0] as [string, { action: string; fields: Record<string, unknown> }];
  expect(act).toBe('trigger_verb');
  expect(params.action).toBe('create');
  return params.fields;
}

const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

async function pick(control: string, option: string) {
  fireEvent.click(screen.getByRole('combobox', { name: control }));
  fireEvent.click(await screen.findByRole('option', { name: option }));
}

beforeEach(() => {
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello({}, ['trigger_verb'], [], undefined, []);
  useExtensions.setState({
    data: {
      ...useExtensions.getState().data,
      workflows: [{ slug: 'catalogue-rebuild', name: 'Catalogue rebuild' }],
      agents: [{ slug: 'reporter', name: 'Reporter' }],
    } as never,
  });
  useProjects.setState({
    data: { ...useProjects.getState().data, projects: [{ slug: 'vori', name: 'Vori' }] } as never,
  });
  mockAct.mockReset().mockImplementation(
    (_a: string, _p: unknown, cb: (ok: boolean, why: string, data: unknown) => void) =>
      cb(true, '', { item: { slug: 'morning-digest' } }),
  );
});

afterEach(() => vi.restoreAllMocks());

describe('TriggerEditModal (create)', () => {
  test('every 30 minutes → start a workflow, created OFF', async () => {
    render(<TriggerEditModal slug={null} open onClose={() => {}} />);
    type('Name', 'Morning digest');
    await pick('Workflow', 'Catalogue rebuild');
    fireEvent.click(screen.getByText('Create'));
    await waitFor(() => expect(mockAct).toHaveBeenCalled());
    expect(fields()).toEqual({
      name: 'Morning digest', enabled: false,
      trigger_source: { kind: 'schedule', interval_s: 1800 },
      condition: null,
      action: { kind: 'workflow', workflow: 'catalogue-rebuild' },
    });
  });

  test('"Turn on now" ticks enabled', async () => {
    render(<TriggerEditModal slug={null} open onClose={() => {}} />);
    type('Name', 'n');
    fireEvent.click(screen.getByText('Ask me'));
    type('Action', 'Review the report');
    fireEvent.click(screen.getByLabelText('Turn on now'));
    fireEvent.click(screen.getByText('Create'));
    await waitFor(() => expect(mockAct).toHaveBeenCalled());
    expect(fields().enabled).toBe(true);
  });

  test.each([
    ['A task finishes', { kind: 'task_finished' }],
    ['Ginu starts', { kind: 'startup' }],
  ])('%s sends no extra fields', async (label, source) => {
    render(<TriggerEditModal slug={null} open onClose={() => {}} />);
    type('Name', 'n');
    fireEvent.click(screen.getByText(label));
    fireEvent.click(screen.getByText('Ask me'));
    type('Action', 'Look at it');
    fireEvent.click(screen.getByText('Create'));
    await waitFor(() => expect(mockAct).toHaveBeenCalled());
    expect(fields()).toMatchObject({ trigger_source: source, action: { kind: 'attention', action: 'Look at it' } });
  });

  test('a file change sends the path and how often to look', async () => {
    render(<TriggerEditModal slug={null} open onClose={() => {}} />);
    type('Name', 'n');
    fireEvent.click(screen.getByText('A file changes'));
    type('Path or glob', 'docs/**/*.md');
    fireEvent.click(screen.getByText('Ask me'));
    type('Action', 'Look at it');
    fireEvent.click(screen.getByText('Create'));
    await waitFor(() => expect(mockAct).toHaveBeenCalled());
    expect(fields().trigger_source).toEqual({ kind: 'file_change', target: 'docs/**/*.md', poll_s: 300 });
  });

  test('at a time sends ISO with an offset', async () => {
    render(<TriggerEditModal slug={null} open onClose={() => {}} />);
    type('Name', 'n');
    fireEvent.click(screen.getByText('At a time'));
    type('Date and time', '2099-01-02T09:00');
    fireEvent.click(screen.getByText('Ask me'));
    type('Action', 'Look at it');
    fireEvent.click(screen.getByText('Create'));
    await waitFor(() => expect(mockAct).toHaveBeenCalled());
    expect((fields().trigger_source as { at: string }).at).toMatch(/^2099-01-02T09:00:00[+-]\d\d:\d\d$/);
  });

  test('file a task sends agent, brief and project', async () => {
    render(<TriggerEditModal slug={null} open onClose={() => {}} />);
    type('Name', 'n');
    fireEvent.click(screen.getByText('File a task'));
    await pick('Agent', 'Reporter');
    type('Brief', 'Write the digest');
    await pick('Project', 'Vori');
    fireEvent.click(screen.getByText('Create'));
    await waitFor(() => expect(mockAct).toHaveBeenCalled());
    expect(fields().action).toEqual({ kind: 'task', agent: 'reporter', brief: 'Write the digest', project: 'vori' });
  });

  test('refuses an incomplete form without calling the server', () => {
    render(<TriggerEditModal slug={null} open onClose={() => {}} />);
    fireEvent.click(screen.getByText('Create'));
    expect(mockAct).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent('name: required');
  });

  test('the server refusal shows in the footer in its own words, and the modal stays open', async () => {
    mockAct.mockImplementation((_a: string, _p: unknown, cb: (ok: boolean, why: string) => void) =>
      cb(false, 'trigger_source.interval_s: required'));
    const onClose = vi.fn();
    render(<TriggerEditModal slug={null} open onClose={onClose} />);
    type('Name', 'n');
    fireEvent.click(screen.getByText('Ask me'));
    type('Action', 'Look at it');
    fireEvent.click(screen.getByText('Create'));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('trigger_source.interval_s: required'));
    expect(onClose).not.toHaveBeenCalled();
  });

  test('on success it closes and hands over the new slug', async () => {
    const onClose = vi.fn(); const onCreated = vi.fn();
    render(<TriggerEditModal slug={null} open onClose={onClose} onCreated={onCreated} />);
    type('Name', 'n');
    fireEvent.click(screen.getByText('Ask me'));
    type('Action', 'Look at it');
    fireEvent.click(screen.getByText('Create'));
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith('morning-digest'));
    expect(onClose).toHaveBeenCalled();
  });
});
