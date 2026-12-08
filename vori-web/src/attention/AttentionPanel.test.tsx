/**
 * The panel draws the server's ranked items as action cards: the action as
 * the headline, why, a goal/source tag, buttons by kind, goal headings, and
 * the safe subset against a backend with no `items`.
 */
import { beforeEach, expect, test, vi } from 'vitest';
import { fireEvent, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { AgentRecord, AttentionRow } from 'vori-types';
import { renderWithProviders as render } from '../testUtils';
import { connection } from '../connection/connection';
import { useAgents, useAttention, useNotices, usePermissions } from '../store/slices';
import { useWiredStore } from '../store/wired';
import { useStage } from './stage';
import { AttentionPanel, groupByGoal, SNOOZE_S } from './AttentionPanel';
import { Bell } from './Bell';
import { deriveStageItems } from './stage';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const row = (over: Partial<AttentionRow> = {}): AttentionRow => ({
  id: 'att_aaaaaaaaaaaa', action: 'Review the engine-switching research', kind: 'review',
  why: 'the lane produced a spec', ref: '', goal_kind: '', goal_id: '', source_kind: 'lane',
  source_id: 'run1', parts: [], n_parts: 0, done_when: 'manual', due_at: 0, not_before: 0,
  facts: {}, state: 'open', raised_at: 100, seen_at: 0, closed_at: 0, closed_by: '', closed_note: '',
  ...over,
});

const setItems = (items: AttentionRow[] | undefined, closed?: unknown[]) =>
  useAttention.getState().apply({
    queue: [], awaiting_answer: false, pending_consent: {},
    pacing: { gap_s: 0, nudge_gap_s: 0, unanswered: 0, muted: false, silent_until: 0 },
    ...(items === undefined ? {} : { items }),
    ...(closed === undefined ? {} : { closed_for_you: closed }),
  } as never, 2);

const renderBoth = () => render(<MemoryRouter><Bell /><AttentionPanel /></MemoryRouter>);
const card = (id: string) => document.querySelector(`[data-item="${id}"]`) as HTMLElement;
const acted = () => (connection.act as ReturnType<typeof vi.fn>).mock.calls;

beforeEach(() => {
  vi.clearAllMocks();
  useWiredStore.getState().setFromHello({});
  usePermissions.getState().apply({ pending: [], standing_grants: [], server_grants: [], tool_grants: [], mode: '' }, 1);
  useAgents.getState().apply({ agents: {}, scratchpad: {} }, 1);
  useNotices.getState().apply({ items: [], dismissed: [], checked_at: null }, 1);
  setItems([]);
  useStage.getState().openPanel(false);
});

test('a lane that merely finished puts nothing on the bell: no items, no card, no count', () => {
  useAgents.getState().apply({ agents: { 'website-42': { label: 'website-42', title: 'Ship', status: 'finished', updated_at: 1,
    needs_you: true, follow_up: 'decide on task/x' } as AgentRecord }, scratchpad: {} }, 2);
  renderBoth();
  expect(screen.getByRole('button', { name: 'attention — 0 outstanding' })).toBeInTheDocument();
  expect(screen.getByText('Nothing needs you right now')).toBeInTheDocument();
  expect(screen.queryByText(/website-42/)).toBeNull();
});

test('against a server that does not serve the item acts, Mark handled and Not needed are disabled', () => {
  useWiredStore.getState().setFromHello({}, ['approve', 'deny']);
  setItems([row()]);
  renderBoth();
  const c = within(card('att_aaaaaaaaaaaa'));
  expect(c.getByRole('button', { name: 'Mark handled' })).toBeDisabled();
  expect(c.getByRole('button', { name: 'Not needed' })).toBeDisabled();
});

test('a card shows the action as its headline, then why, then the goal and source tag', () => {
  setItems([row({ goal_id: 'scratchpad', goal_kind: 'stream' })]);
  renderBoth();
  const c = card('att_aaaaaaaaaaaa');
  expect(within(c).getByText('Review the engine-switching research')).toBeInTheDocument();
  expect(within(c).getByText('the lane produced a spec')).toBeInTheDocument();
  expect(within(c).getByText('scratchpad · lane')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'attention — 1 outstanding' })).toBeInTheDocument();
});

test('the panel lists items in the order the server ranked them', () => {
  setItems([row({ id: 'att_1', action: 'Approve the spend', kind: 'approve' }),
            row({ id: 'att_2', action: 'Book the piano tuner', kind: 'do' }),
            row({ id: 'att_3', action: 'Acknowledge the scan', kind: 'acknowledge' })]);
  renderBoth();
  const order = [...document.querySelectorAll('[data-item]')].map((e) => e.getAttribute('data-item'));
  expect(order).toEqual(['att_1', 'att_2', 'att_3']);
});

test('a review has Open, Mark handled, Snooze and Not needed, and no Acknowledge', () => {
  setItems([row({ ref: 'recwire' })]);
  renderBoth();
  const c = within(card('att_aaaaaaaaaaaa'));
  for (const name of ['Open', 'Mark handled', 'Snooze', 'Not needed']) {
    expect(c.getByRole('button', { name })).toBeInTheDocument();
  }
  expect(c.queryByRole('button', { name: 'Acknowledge' })).toBeNull();
});

test('Open is the one solid button on a review; Mark handled is quiet', () => {
  setItems([row({ ref: 'recwire' })]);
  renderBoth();
  const c = within(card('att_aaaaaaaaaaaa'));
  expect(c.getByRole('button', { name: 'Open' }).style.background).toContain('var(--fg)');
  expect(c.getByRole('button', { name: 'Mark handled' }).style.background).not.toContain('var(--fg)');
});

test('Mark handled resolves, Not needed drops, Snooze hides for an hour: each sends its own act with the id', () => {
  setItems([row()]);
  renderBoth();
  const c = within(card('att_aaaaaaaaaaaa'));
  fireEvent.click(c.getByRole('button', { name: 'Mark handled' }));
  expect(acted()[0].slice(0, 2)).toEqual(['attention_resolve', { id: 'att_aaaaaaaaaaaa' }]);
  fireEvent.click(c.getByRole('button', { name: 'Not needed' }));
  expect(acted()[1].slice(0, 2)).toEqual(['attention_drop', { id: 'att_aaaaaaaaaaaa' }]);
  const before = Math.floor(Date.now() / 1000);
  fireEvent.click(c.getByRole('button', { name: 'Snooze' }));
  const [name, args] = acted()[2];
  expect(name).toBe('attention_snooze');
  expect(args.id).toBe('att_aaaaaaaaaaaa');
  expect(args.until).toBeGreaterThanOrEqual(before + SNOOZE_S);
  expect(args.until).toBeLessThanOrEqual(before + SNOOZE_S + 5);
});

test('an acknowledgement has Acknowledge and no Mark handled', () => {
  setItems([row({ kind: 'acknowledge', action: 'Acknowledge the scan results' })]);
  renderBoth();
  const c = within(card('att_aaaaaaaaaaaa'));
  expect(c.queryByRole('button', { name: 'Mark handled' })).toBeNull();
  fireEvent.click(c.getByRole('button', { name: 'Acknowledge' }));
  expect(acted()[0].slice(0, 2)).toEqual(['attention_acknowledge', { id: 'att_aaaaaaaaaaaa' }]);
});

test('a live permission ask has Approve and Deny, and no Mark handled, Snooze or Not needed', () => {
  usePermissions.getState().apply({
    pending: [{ agent: 'a', action_class: 'push', obj: 'git push', irreversible: true, asked_at: 7,
                tool_input: {}, tool: 'Bash', can_always: false }],
    standing_grants: [], server_grants: [], tool_grants: [], mode: '',
  }, 2);
  setItems([row({ id: 'perm:a:7', action: 'Approve git push', kind: 'approve', facts: { live: true, irreversible: true } })]);
  renderBoth();
  const c = within(card('perm:a:7'));
  fireEvent.click(c.getByRole('button', { name: 'Approve' }));
  fireEvent.click(c.getByRole('button', { name: 'Deny' }));
  expect(acted().map((x) => x[0])).toEqual(['approve', 'deny']);
  for (const name of ['Mark handled', 'Snooze', 'Not needed']) expect(c.queryByRole('button', { name })).toBeNull();
});

test('a live gate never offers Mark handled, Snooze or Not needed', () => {
  setItems([row({ id: 'blocked:lane-7', action: 'Answer lane-7: Which branch?', kind: 'answer', facts: { live: true } }),
            row({ id: 'trigger:flaky', action: 'Fix or pause the failing trigger flaky', kind: 'do', facts: { live: true } })]);
  renderBoth();
  for (const id of ['blocked:lane-7', 'trigger:flaky']) {
    const c = within(card(id));
    for (const name of ['Mark handled', 'Snooze', 'Not needed']) expect(c.queryByRole('button', { name })).toBeNull();
  }
  expect(within(card('trigger:flaky')).getByRole('button', { name: 'Pause' })).toBeInTheDocument();
  expect(within(card('blocked:lane-7')).getByRole('button', { name: 'Open' })).toBeInTheDocument();
});

test('Pause sends trigger_pause with the slug', () => {
  setItems([row({ id: 'trigger:flaky', action: 'Fix or pause the failing trigger flaky', kind: 'do', facts: { live: true } })]);
  renderBoth();
  fireEvent.click(screen.getByRole('button', { name: 'Pause' }));
  expect(acted()[0].slice(0, 2)).toEqual(['trigger_pause', { slug: 'flaky' }]);
});

test('folded parts show as a checklist under the card', () => {
  const parts = [1, 2, 3].map((n) => ({ source_id: `r${n}`, action: `Review part ${n}`, why: '', ref: '', at: n }));
  setItems([row({ action: 'Review scratchpad: 3 results', parts, n_parts: 3 })]);
  renderBoth();
  const c = within(card('att_aaaaaaaaaaaa'));
  expect(c.getAllByRole('listitem').map((e) => e.textContent)).toEqual(['Review part 1', 'Review part 2', 'Review part 3']);
});

test('a due time prints on the card', () => {
  setItems([row({ kind: 'do', action: 'Book the piano tuner', due_at: Date.now() / 1000 + 3 * 3600 + 60 })]);
  renderBoth();
  expect(screen.getByText('due in 3h')).toBeInTheDocument();
});

// ── goal headings ───────────────────────────────────────────────────────
test('two items for one goal sit under one heading; a lone one gets none', () => {
  setItems([row({ id: 'att_1', action: 'Approve the spend', kind: 'approve', goal_id: 'film' }),
            row({ id: 'att_2', action: 'Review the cut', goal_id: 'site' }),
            row({ id: 'att_3', action: 'Review the score', goal_id: 'film' })]);
  renderBoth();
  const film = screen.getByRole('region', { name: 'film' });
  expect(within(film).getAllByText(/^(Approve the spend|Review the score)$/)).toHaveLength(2);
  expect(screen.queryByRole('region', { name: 'site' })).toBeNull();
});

test('groupByGoal keeps the server order: a group sits where its first item was', () => {
  const items = deriveStageItems([
    row({ id: 'att_1', goal_id: 'film' }), row({ id: 'att_2' }), row({ id: 'att_3', goal_id: 'film' }),
  ]);
  const groups = groupByGoal(items);
  expect(groups.map((g) => [g.goal, g.items.map((i) => i.id)])).toEqual([
    ['film', ['att_1', 'att_3']], ['', ['att_2']],
  ]);
});

// ── an old backend: no `items` ──────────────────────────────────────────
test('a backend with no items shows a parked permission as one action card', () => {
  useAgents.getState().apply({ agents: { 'website-42': { label: 'website-42', title: 'Ship', status: 'blocked', updated_at: 1,
    needs_you: true, question: 'permission to push' } as AgentRecord }, scratchpad: {} }, 2);
  usePermissions.getState().apply({
    pending: [{ agent: 'website-42', action_class: 'push', obj: 'push', irreversible: false,
                asked_at: 5, tool_input: {}, tool: 'Bash', can_always: false }],
    standing_grants: [], server_grants: [], tool_grants: [], mode: '',
  }, 2);
  setItems(undefined);
  renderBoth();
  expect(screen.getByRole('button', { name: 'attention — 1 outstanding' })).toBeInTheDocument();
  expect(screen.getByText('Approve push')).toBeInTheDocument();
  expect(screen.queryByText(/permission to push/)).toBeNull();
});

test('a backend with no items shows a blocked question but never a finished lane', () => {
  useAgents.getState().apply({ agents: {
    'website-42': { label: 'website-42', title: 'Ship', status: 'blocked', updated_at: 1, needs_you: true, question: 'Which branch?' } as AgentRecord,
    'quiet-1': { label: 'quiet-1', title: 'Q', status: 'finished', updated_at: 1, needs_you: true, follow_up: 'merge it' } as AgentRecord,
  }, scratchpad: {} }, 2);
  setItems(undefined);
  renderBoth();
  expect(screen.getByText('Answer website-42: Which branch?')).toBeInTheDocument();
  expect(screen.queryByText(/quiet-1/)).toBeNull();
  expect(screen.getByRole('button', { name: 'attention — 1 outstanding' })).toBeInTheDocument();
});

// ── service notices ─────────────────────────────────────────────────────
const live = (over: Record<string, unknown> = {}) => ({
  id: 'relay', severity: 'warning', title: 'Phone connections are slow',
  body: 'Desktop is fine. Reconnecting can take a minute.',
  starts: '2020-01-01T00:00:00Z', ends: '2099-01-01T00:00:00Z', ...over,
});
const setNotices = (items: unknown[], dismissed: string[] = []) =>
  useNotices.getState().apply({ items: items as never, dismissed, checked_at: null }, 2);

test('a notice from an old backend is a card with its title, body and the source', () => {
  setItems(undefined);
  setNotices([live()]);
  renderBoth();
  const c = document.querySelector('[data-notice]') as HTMLElement;
  expect(c).toHaveTextContent('Phone connections are slow');
  expect(c).toHaveTextContent('Desktop is fine. Reconnecting can take a minute.');
});

test('the notice body is text, never markup: a <b> shows literally', () => {
  setItems(undefined);
  setNotices([live({ body: '<b>bold</b> and **stars**' })]);
  renderBoth();
  expect(screen.getByText('<b>bold</b> and **stars**')).toBeInTheDocument();
  expect(document.querySelector('[data-notice] b')).toBeNull();
});

test('close sends notice_dismiss with the id, on a served notice item too', () => {
  setItems([row({ id: 'notice:relay', action: 'Acknowledge the notice: Slow', kind: 'acknowledge', facts: { live: true } })]);
  renderBoth();
  fireEvent.click(screen.getByRole('button', { name: 'close notice' }));
  expect(acted()[0].slice(0, 2)).toEqual(['notice_dismiss', { id: 'relay' }]);
});

test('a dismissed or expired notice from an old backend is gone and the bell drops the count', () => {
  setItems(undefined);
  setNotices([live(), live({ id: 'old', ends: '2020-06-01T00:00:00Z' })], ['relay']);
  renderBoth();
  expect(screen.queryByText('Phone connections are slow')).toBeNull();
  expect(screen.getByRole('button', { name: 'attention — 0 outstanding' })).toBeInTheDocument();
  expect(screen.getByText('Nothing needs you right now')).toBeInTheDocument();
});

test('details appears only with an https url, opens a new tab, and no url means no link', () => {
  setItems(undefined);
  setNotices([live({ url: 'https://ginu.ai/status' })]);
  const { unmount } = renderBoth();
  const link = screen.getByRole('link', { name: 'details' });
  expect(link).toHaveAttribute('href', 'https://ginu.ai/status');
  expect(link).toHaveAttribute('target', '_blank');
  expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'));
  unmount();
  setNotices([live()]);
  renderBoth();
  expect(screen.queryByRole('link', { name: 'details' })).toBeNull();
});

// ── closed for you (D6) ─────────────────────────────────────────────────
const closed = (over: Record<string, unknown> = {}) => ({
  id: 'att_zzzzzzzzzzzz', action: 'Review the cut', state: 'done', closed_by: 'auto',
  closed_note: 'branch task/cut merged into main', closed_at: Date.now() / 1000 - 600, ...over,
});

test('what Ginu closed for the user is listed with who closed it and the note that says how it knew', () => {
  setItems([], [closed(), closed({ id: 'att_yyyyyyyyyyyy', action: 'Book the piano tuner', state: 'dropped',
    closed_by: 'conversation', closed_note: 'the tuner is already booked' })]);
  renderBoth();
  const list = screen.getByRole('region', { name: 'closed for you' });
  expect(within(list).getAllByRole('listitem')).toHaveLength(2);
  expect(list).toHaveTextContent('Review the cut');
  expect(list).toHaveTextContent('branch task/cut merged into main');
  expect(list).toHaveTextContent('by Ginu');
  expect(list).toHaveTextContent('the tuner is already booked');
});

test('nothing closed for the user, or a backend that does not send the list: no section at all', () => {
  setItems([row()], []);
  const { unmount } = renderBoth();
  expect(screen.queryByRole('region', { name: 'closed for you' })).toBeNull();
  unmount();
  setItems([row()]);
  renderBoth();
  expect(screen.queryByRole('region', { name: 'closed for you' })).toBeNull();
});

test('a closed-for-you row is history: it has no buttons and does not count on the bell', () => {
  setItems([], [closed()]);
  renderBoth();
  const list = within(screen.getByRole('region', { name: 'closed for you' }));
  expect(list.queryAllByRole('button')).toHaveLength(0);
  expect(screen.getByRole('button', { name: 'attention — 0 outstanding' })).toBeInTheDocument();
});
