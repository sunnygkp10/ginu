/**
 * The permission card's close (×): it hides the card and answers nothing.
 * It is not a deny — the ask stays parked, the card stays in the slice, and
 * the Home row can bring it back.
 */
import { beforeEach, expect, test, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import type { PermissionAsk } from 'vori-types';
import { renderWithProviders as render } from '../testUtils';
import { connection } from '../connection/connection';
import { useWiredStore } from '../store/wired';
import { PermissionCard, QueueCard } from './AttentionCard';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const ask = (over: Partial<PermissionAsk> = {}): PermissionAsk => ({
  agent: 'linuxvm', request_id: 'req-9', action_class: 'shell', obj: 'ssh into the vm',
  irreversible: false, asked_at: 100, tool_input: {}, tool: 'Bash', can_always: false, ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  useWiredStore.getState().setFromHello(
    {}, ['approve', 'deny', 'always', 'permission_dismiss', 'permission_reopen']);
});

test('the close dismisses the card by its request id and never approves or denies', () => {
  render(<PermissionCard ask={ask()} />);
  fireEvent.click(screen.getByRole('button', { name: /dismiss without answering/i }));
  const acts = vi.mocked(connection.act).mock.calls.map((c) => c[0]);
  expect(acts).toEqual(['permission_dismiss']);
  expect(vi.mocked(connection.act).mock.calls[0][1]).toEqual({ request_id: 'req-9', agent: 'linuxvm' });
});

test('every card has the close, including one waiting in VS Code', () => {
  render(<PermissionCard ask={ask({ origin: 'ide:t1', fallback: false })} />);
  expect(screen.getByRole('button', { name: /dismiss without answering/i })).toBeInTheDocument();
});

test('the close is disabled on a server that does not serve it', () => {
  useWiredStore.getState().setFromHello({}, ['approve', 'deny']);
  render(<PermissionCard ask={ask()} />);
  expect(screen.getByRole('button', { name: /dismiss without answering/i })).toBeDisabled();
});

// permission modes §5.2: the card says why an ask reached you.
test('a judge escalation shows the judge’s reason under the object', () => {
  render(<PermissionCard ask={ask({ why: 'judge', reason: 'the brief doesn’t cover it',
    why_line: 'I wasn’t sure: the brief doesn’t cover it' })} />);
  expect(screen.getByText('I wasn’t sure: the brief doesn’t cover it')).toBeInTheDocument();
});

test('a serious ask says it always asks and never offers "always allow"', () => {
  render(<PermissionCard ask={ask({ action_class: 'push', obj: 'push to origin/main', why: 'serious',
    why_line: 'this one always asks', can_always: true, can_always_server: true, server: 'x' })} />);
  expect(screen.getByText('this one always asks')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /always allow/i })).toBeNull();
});

test('an ask from the mode you chose carries no extra line', () => {
  const { container } = render(<PermissionCard ask={ask({ why: 'mode', why_line: '' })} />);
  expect(container.textContent).not.toMatch(/always asks|wasn’t sure/);
});

test('both attention cards mark themselves as glass cards, so secondary text steps up inside a frosted panel', () => {
  const { container } = render(<>
    <PermissionCard ask={ask()} />
    <QueueCard item={{ id: 'q1', source: 'a', text: 'hello', queued_at: 1 } as never} />
  </>);
  expect(container.querySelectorAll('[data-glass-card]')).toHaveLength(2);
});
