import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { PauseMenu } from './PauseMenu';

const act = vi.fn();
vi.mock('../../connection/connection', () => ({
  connection: { act: (...a: unknown[]) => act(...a) },
}));

beforeEach(() => {
  act.mockReset();
  act.mockImplementation((_n: string, _p: unknown, cb: (ok: boolean, why: string) => void) => cb(true, ''));
});

const open = () => fireEvent.click(screen.getByRole('button', { name: /Pause/ }));
const sent = () => act.mock.calls.map((c) => c[1]);

describe('PauseMenu', () => {
  test('the menu lists three items, "Pause after this step" first, and sends nothing on open', async () => {
    render(<PauseMenu runId="wf@1" state="running" />);
    open();
    const items = await screen.findAllByRole('menuitem');
    expect(items.map((i) => i.querySelector('span')?.textContent)).toEqual(
      ['Pause after this step', 'Pause now', 'Stop the run']);
    expect(act).not.toHaveBeenCalled();
  });
  test('Pause after this step sends the verb at once, without now', async () => {
    render(<PauseMenu runId="wf@1" state="running" />);
    open();
    fireEvent.click(await screen.findByRole('menuitem', { name: /Pause after this step/ }));
    await waitFor(() => expect(act).toHaveBeenCalledTimes(1));
    expect(sent()[0]).toEqual({ action: 'pause', run_id: 'wf@1' });
  });
  test('Pause now confirms first, says what happens, and only then sends now', async () => {
    render(<PauseMenu runId="wf@1" state="running" />);
    open();
    fireEvent.click(await screen.findByRole('menuitem', { name: /Pause now/ }));
    expect(await screen.findByText(/branch and worktree are kept/)).toBeTruthy();
    expect(act).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Pause now' }));
    await waitFor(() => expect(act).toHaveBeenCalledTimes(1));
    expect(sent()[0]).toEqual({ action: 'pause', run_id: 'wf@1', now: true });
  });
  test('cancelling the Pause now confirmation sends nothing', async () => {
    render(<PauseMenu runId="wf@1" state="running" />);
    open();
    fireEvent.click(await screen.findByRole('menuitem', { name: /Pause now/ }));
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
    expect(act).not.toHaveBeenCalled();
  });
  test('Stop the run confirms first, then cancels the run', async () => {
    render(<PauseMenu runId="wf@1" state="running" />);
    open();
    fireEvent.click(await screen.findByRole('menuitem', { name: /Stop the run/ }));
    expect(await screen.findByText(/nothing after it runs/)).toBeTruthy();
    expect(act).not.toHaveBeenCalled();
    fireEvent.click(screen.getAllByRole('button', { name: 'Stop the run' }).at(-1)!);
    await waitFor(() => expect(act).toHaveBeenCalledTimes(1));
    expect(sent()[0]).toMatchObject({ action: 'cancel', run_id: 'wf@1' });
  });
  test.each(['paused', 'pausing'])('%s shows Resume in place of Pause, with Stop still there', async (state) => {
    render(<PauseMenu runId="wf@1" state={state} />);
    expect(screen.queryByRole('button', { name: /^Pause/ })).toBeNull();
    expect(screen.getByRole('button', { name: /Stop the run/ })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Resume/ }));
    await waitFor(() => expect(act).toHaveBeenCalledTimes(1));
    expect(sent()[0]).toEqual({ action: 'resume', run_id: 'wf@1' });
  });
  test('a run waiting on you offers only Stop', () => {
    render(<PauseMenu runId="wf@1" state="checkpoint" />);
    expect(screen.queryByRole('button', { name: /^Pause/ })).toBeNull();
    expect(screen.getByRole('button', { name: /Stop the run/ })).toBeTruthy();
  });
  test("a refusal is shown in the server's words", async () => {
    act.mockImplementation((_n: string, _p: unknown, cb: (ok: boolean, why: string) => void) => cb(false, 'not live'));
    render(<PauseMenu runId="wf@1" state="paused" />);
    fireEvent.click(screen.getByRole('button', { name: /Resume/ }));
    expect((await screen.findByRole('alert')).textContent).toBe('not live');
  });
});
