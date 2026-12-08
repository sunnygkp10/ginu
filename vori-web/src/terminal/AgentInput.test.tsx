/**
 * A message typed to an agent must not look like it vanished. It is shown at
 * once (marked "sent to <role>"), is handed to the agent's own stream by the
 * server on success, and stays — marked and retryable — when delivery fails.
 * It belongs to ONE agent: another agent's input and stream never show it.
 */
import { act, fireEvent, renderHook, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useLive } from '../store/live';
import { useWiredStore } from '../store/wired';
import { useAgentTerm } from '../store/useAgentTerm';
import { colorizeTailLine } from './colorize';

type Ack = (ok: boolean, why?: string) => void;
const acts: { name: string; params: { label: string; text: string }; ack: Ack }[] = [];
vi.mock('../connection/connection', () => ({
  connection: {
    act: vi.fn((name: string, params: { label: string; text: string }, ack: Ack) => {
      acts.push({ name, params, ack });
    }),
    query: vi.fn(),
  },
}));

const { AgentInput } = await import('./AgentInput');

function type(label: string, text: string) {
  fireEvent.change(screen.getByPlaceholderText(`type to ${label}: routed through Ginu`), { target: { value: text } });
  fireEvent.click(screen.getByLabelText(`send to ${label}`));
}

beforeEach(() => {
  acts.length = 0;
  useWiredStore.setState({ ready: true, acts: new Set(['agent_send']) });
  useLive.setState({ tails: {} });
});

describe('AgentInput', () => {
  test('shows the message at once, marked with who it went to', () => {
    render(<AgentInput label="alpha" role="reviewer" />);
    type('alpha', 'use the staging db');
    expect(acts).toHaveLength(1);
    const out = screen.getByTestId('outgoing');
    expect(out).toHaveTextContent('you sent to reviewer');
    expect(out).toHaveTextContent('use the staging db');
    expect(out).toHaveTextContent('sending…');
  });

  test('on success the local copy hands over to the stream line', async () => {
    render(<AgentInput label="alpha" role="reviewer" />);
    type('alpha', 'hello');
    act(() => acts[0].ack(true));
    await waitFor(() => expect(screen.queryByTestId('outgoing')).toBeNull());
  });

  test('a failed delivery stays, says why, and can be retried', async () => {
    render(<AgentInput label="alpha" />);
    type('alpha', 'redirect please');
    act(() => acts[0].ack(false, 'alpha is done and its process is gone'));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Not delivered — alpha is done and its process is gone');
    expect(alert).toHaveTextContent('redirect please');
    fireEvent.click(screen.getByText('Retry'));
    expect(acts).toHaveLength(2);
    expect(acts[1].params).toEqual({ label: 'alpha', text: 'redirect please' });
  });

  test('Edit puts a failed message back in the box', async () => {
    render(<AgentInput label="alpha" />);
    type('alpha', 'fix this');
    act(() => acts[0].ack(false, 'no'));
    fireEvent.click(await screen.findByText('Edit'));
    expect(screen.queryByTestId('outgoing')).toBeNull();
    expect(screen.getByPlaceholderText('type to alpha: routed through Ginu')).toHaveValue('fix this');
  });

  test("agent A's message does not appear in agent B's panel", () => {
    render(<><AgentInput key="a" label="alpha" /><AgentInput key="b" label="beta" /></>);
    type('alpha', 'only for alpha');
    expect(screen.getAllByTestId('outgoing')).toHaveLength(1);
    expect(screen.getByTestId('outgoing')).toHaveTextContent('sent to alpha');
    expect(acts.map((a) => a.params.label)).toEqual(['alpha']);
  });

  test("a line echoed into A's stream is not in B's lines", () => {
    useLive.getState().pushTail('alpha', '▌ you  sent to reviewer');
    useLive.getState().pushTail('alpha', '▌ only for alpha');
    const a = renderHook(() => useAgentTerm('alpha', null)).result.current.lines;
    const b = renderHook(() => useAgentTerm('beta', null)).result.current.lines;
    expect(a).toContain('▌ only for alpha');
    expect(b.join('\n')).not.toContain('only for alpha');
  });
});

describe('colorizeTailLine on a sent message', () => {
  test('inks the gutter lines in the --you slot, header bold', () => {
    const head = colorizeTailLine('▌ you  sent to reviewer');
    const body = colorizeTailLine('▌ push to main permission check');
    expect(head).toContain('\x1b[38;5;16m\x1b[1m');
    expect(body.startsWith('\x1b[38;5;16m')).toBe(true);
    // the user's words never hit the "permission" alarm colour
    expect(body).not.toContain('\x1b[33m');
  });
});
