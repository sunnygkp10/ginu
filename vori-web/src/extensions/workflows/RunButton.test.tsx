import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { RunButton } from './RunButton';
import { requiredInputs, runBlockReason } from './format';

const act = vi.fn();
vi.mock('../../connection/connection', () => ({
  connection: { act: (...a: unknown[]) => act(...a) },
}));

beforeEach(() => {
  act.mockReset();
  act.mockImplementation((_n: string, _p: unknown, cb: (ok: boolean, why: string) => void) => cb(true, ''));
});

describe('runBlockReason', () => {
  test('each reason, in the order a person would fix them', () => {
    const base = { enabled: true, problemSteps: 0, live: false };
    expect(runBlockReason(base)).toBeNull();
    expect(runBlockReason({ ...base, enabled: false, problemSteps: 2, live: true })).toBe('Switched off');
    expect(runBlockReason({ ...base, problemSteps: 2, live: true })).toBe('Has problems: fix the 2 marked steps');
    expect(runBlockReason({ ...base, problemSteps: 1 })).toBe('Has problems: fix the 1 marked step');
    expect(runBlockReason({ ...base, live: true })).toBe('Already running');
    expect(runBlockReason({ ...base, live: true, onBusy: 'skip' })).toBe('Already running');
  });
  test('a live run does not block when the workflow queues or replaces', () => {
    expect(runBlockReason({ enabled: true, problemSteps: 0, live: true, onBusy: 'queue' })).toBeNull();
    expect(runBlockReason({ enabled: true, problemSteps: 0, live: true, onBusy: 'cancel_running' })).toBeNull();
  });
});

test('requiredInputs: required and without a default', () => {
  expect(requiredInputs([
    { name: 'a', required: true }, { name: 'b', required: true, default: 'x' },
    { name: 'c' }, { name: 'd', required: true, default: '' },
  ]).map((i) => i.name)).toEqual(['a', 'd']);
});

describe('RunButton', () => {
  test('no required inputs: Run sends the act at once, by the screen', async () => {
    render(<RunButton slug="wf" name="WF" inputs={[]} blockedReason={null} />);
    fireEvent.click(screen.getByRole('button', { name: /Run/ }));
    await waitFor(() => expect(act).toHaveBeenCalledTimes(1));
    expect(act.mock.calls[0][0]).toBe('workflow_verb');
    expect(act.mock.calls[0][1]).toEqual({ action: 'run', slug: 'wf', by: 'screen' });
  });
  test('a blocked workflow shows its reason and sends nothing', () => {
    render(<RunButton slug="wf" name="WF" inputs={[]} blockedReason="Switched off" />);
    expect(screen.getByText('Switched off')).toBeTruthy();
    const btn = screen.getByRole('button', { name: /Run/ }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    fireEvent.click(btn);
    expect(act).not.toHaveBeenCalled();
  });
  test('required inputs open a dialog, labelled by their ask text; nothing is sent until filled', async () => {
    render(<RunButton slug="wf" name="WF" blockedReason={null}
      inputs={[{ name: 'repo', required: true, ask: 'Which repo?' }]} />);
    fireEvent.click(screen.getByRole('button', { name: /Run/ }));
    expect(act).not.toHaveBeenCalled();
    const field = await screen.findByLabelText('Which repo?');
    const go = screen.getAllByRole('button', { name: 'Run' }).at(-1) as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    fireEvent.change(field, { target: { value: 'ginu' } });
    fireEvent.click(screen.getAllByRole('button', { name: 'Run' }).at(-1)!);
    await waitFor(() => expect(act).toHaveBeenCalledTimes(1));
    expect(act.mock.calls[0][1]).toEqual({
      action: 'run', slug: 'wf', by: 'screen', inputs: { repo: 'ginu' } });
  });
  test("a server refusal shows in the dialog in the server's words", async () => {
    act.mockImplementation((_n: string, _p: unknown, cb: (ok: boolean, why: string) => void) => cb(false, 'repo: not a repo'));
    render(<RunButton slug="wf" name="WF" blockedReason={null}
      inputs={[{ name: 'repo', required: true }]} />);
    fireEvent.click(screen.getByRole('button', { name: /Run/ }));
    fireEvent.change(await screen.findByLabelText('repo'), { target: { value: 'x' } });
    fireEvent.click(screen.getAllByRole('button', { name: 'Run' }).at(-1)!);
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'repo: not a repo');
  });
});
