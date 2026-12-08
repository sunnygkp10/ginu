import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useMachine } from '../store/slices';
import { useWiredStore } from '../store/wired';
import { EchoRecheckNotice } from './EchoRecheckNotice';

const send = vi.fn();
vi.mock('../connection/connection', () => ({ connection: { act: (...a: unknown[]) => send(...a), query: vi.fn() } }));
const baseMachine = useMachine.getState().data;
const offer = (state: 'asking' | 'checking') => act(() => { useMachine.getState().apply({ ...baseMachine, echo_recheck: { state, pair: 'a → b' } } as never, -1); });

beforeEach(() => { send.mockReset(); useWiredStore.setState({ ready: true, slices: new Set(['machine']), acts: new Set(['echo_recheck_accept', 'echo_recheck_decline']) }); });
afterEach(() => { useMachine.getState().apply(baseMachine, -1); });

test('shows nothing until an offer is open', () => {
  render(<EchoRecheckNotice />);
  expect(screen.queryByRole('alert')).toBeNull();
});
test('Re-check and Not now send their acts', () => {
  render(<EchoRecheckNotice />); offer('asking');
  fireEvent.click(screen.getByRole('button', { name: 'Re-check' }));
  expect(send).toHaveBeenCalledWith('echo_recheck_accept', {}, expect.any(Function));
  act(() => send.mock.calls[0][2](true, ''));
  fireEvent.click(screen.getByRole('button', { name: 'Not now' }));
  expect(send).toHaveBeenCalledWith('echo_recheck_decline', {}, expect.any(Function));
});
test('while checking it says so and offers no buttons', () => {
  render(<EchoRecheckNotice />); offer('checking');
  expect(screen.getByRole('alert')).toHaveTextContent('test sound is playing');
  expect(screen.queryByRole('button')).toBeNull();
});
