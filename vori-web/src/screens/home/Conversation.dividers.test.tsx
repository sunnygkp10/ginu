/**
 * The turn rule: a line above and below each of the user's
 * turns, none around Ginu's; the user's turn as the last item omits the bottom line
 * (the composer's top border is that edge). Live and history-loaded alike.
 * Wire `rule` lines are ignored.
 */
import { act, screen } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { renderWithProviders as render } from '../../testUtils';
import { useConversation } from '../../store/slices';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';
import { connection } from '../../connection/connection';
import { Conversation, withTurnRules } from './Conversation';
import type { ConversationLine } from 'vori-types';

vi.mock('../../connection/connection', () => ({
  connection: { query: vi.fn(), command: vi.fn() },
}));

function seed(lines: ConversationLine[], withConv = false) {
  useConversation.getState().apply(
    { lines, pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0,
      ...(withConv ? { conversation: { id: 'c', started_at: 1, resumed_at: 0, previous: null } } : {}) },
    1,
  );
}
const view = () => render(<MemoryRouter><Conversation /></MemoryRouter>);
const isSep = (el: Element | null) => el?.getAttribute('role') === 'separator';
/** the rendered row that holds `text` */
const row = (text: string | RegExp) => screen.getByText(text).closest('div')!;
const above = (text: string | RegExp) => isSep(row(text).previousElementSibling);
const below = (text: string | RegExp) => isSep(row(text).nextElementSibling);

const you = (t: string): ConversationLine => ({ kind: 'you', text: `▌ you  ${t}` });
const ginu = (t: string): ConversationLine[] =>
  [{ kind: 'header', text: '▌ Ginu' }, { kind: 'claude', text: `  ${t}` }];

beforeEach(() => {
  seed([]);
  useLive.setState({ conn: 'live' });
  useWiredStore.setState({ queries: new Set(['conversation.history']) });
  vi.mocked(connection.query).mockReset()
    .mockResolvedValue({ conv: '', turns: [], has_more: false, started_at: '' });
});

describe('turn rules', () => {
  test('a user turn mid-conversation has a rule above and below', () => {
    seed([...ginu('earlier'), you('middle'), ...ginu('reply')]);
    view();
    expect(above('middle')).toBe(true);
    expect(below('middle')).toBe(true);
  });

  test('a user turn that is last has a rule above only — nothing stacks on the composer', () => {
    seed([...ginu('earlier'), you('last')]);
    view();
    expect(above('last')).toBe(true);
    expect(below('last')).toBe(false);
    expect(screen.getAllByRole('separator')).toHaveLength(1);
  });

  test('the bottom rule appears as soon as a Ginu reply arrives', () => {
    seed([...ginu('earlier'), you('q')]);
    view();
    expect(below('q')).toBe(false);
    act(() => seed([...ginu('earlier'), you('q'), ...ginu('answer')]));
    expect(below('q')).toBe(true);
  });

  test('a Ginu turn has no rule of its own (continued paragraphs included)', () => {
    seed([you('hi'), { kind: 'header', text: '▌ Ginu' }, { kind: 'claude', text: '  one' },
      { kind: 'claude', text: '  two' }, { kind: 'mark', text: '✂ interrupted' }]);
    view();
    expect(above(/Ginu/)).toBe(true); // that is the rule BELOW the user's turn, shared
    expect(screen.getAllByRole('separator')).toHaveLength(1); // none inside or after the reply
    expect(below(/two/)).toBe(false);
  });

  test('consecutive user turns are one group with no line between them', () => {
    seed([...ginu('x'), you('first'), you('second'), ...ginu('y')]);
    view();
    // above the group, below the group — nothing between
    expect(screen.getAllByRole('separator')).toHaveLength(2);
    expect(screen.getByText(/first/).closest('div')).toBe(screen.getByText(/second/).closest('div'));
  });

  test('an interrupt marker between two of the user\'s turns stays visible and does not split them', () => {
    seed([...ginu('x'), you('first'), { kind: 'mark', text: '✂ interrupted' }, you('second'), ...ginu('y')]);
    view();
    expect(screen.getByText(/interrupted/)).toBeTruthy();
    expect(screen.getAllByRole('separator')).toHaveLength(2);
    expect(above('first')).toBe(true);
    expect(below('second')).toBe(true);
  });

  test('a system line between two of the user\'s turns is the same', () => {
    seed([...ginu('x'), you('first'), { kind: 'system', text: 'something happened' }, you('second'), ...ginu('y')]);
    view();
    expect(screen.getByText(/something happened/)).toBeTruthy();
    expect(screen.getAllByRole('separator')).toHaveLength(2);
  });

  test('a Ginu reply between two of the user\'s turns does split them', () => {
    seed([...ginu('x'), you('first'), ...ginu('mid'), you('second'), ...ginu('y')]);
    view();
    expect(screen.getAllByRole('separator')).toHaveLength(4);
  });

  test('interrupt marker inside a last group: one rule, none below', () => {
    seed([...ginu('x'), you('first'), { kind: 'mark', text: '✂ interrupted' }, you('second')]);
    view();
    expect(screen.getByText(/interrupted/)).toBeTruthy();
    expect(screen.getAllByRole('separator')).toHaveLength(1);
    expect(below('second')).toBe(false);
  });

  test("an interrupt marker after Ginu's reply stays", () => {
    seed([you('q'), ...ginu('cut'), { kind: 'mark', text: '✂ interrupted' }, you('again')]);
    view();
    expect(screen.getByText(/interrupted/)).toBeTruthy();
  });

  test('wire rule lines are ignored (no duplicates, none trailing)', () => {
    seed([...ginu('a'), { kind: 'rule', text: '────' }, you('b'), { kind: 'rule', text: '────' }]);
    view();
    expect(screen.getAllByRole('separator')).toHaveLength(1);
    // the last of the user's turns draws no rule below it: the composer's top
    // edge is that line
    const scroller = document.querySelector('[data-search-root="conversation"]')!;
    expect(isSep(scroller.lastElementChild)).toBe(false);
  });

  test('history-loaded turns follow the same rule, including the seam into live', async () => {
    vi.mocked(connection.query).mockResolvedValueOnce({
      conv: 'c',
      turns: [
        { seq: 0, at: '2026-09-29T08:00:00Z', who: 'vori', text: '▌ Ginu\n  hist-reply' },
        { seq: 1, at: '2026-09-29T08:00:01Z', who: 'user', text: '▌ robin  hist-q' },
        { seq: 2, at: '2026-09-29T08:00:02Z', who: 'vori', text: '▌ Ginu\n  hist-answer' },
      ],
      has_more: false,
      started_at: '2026-09-29T08:00:00Z',
    });
    seed([you('live-q')].map((l) => ({ ...l, seq: 3 })), true);
    view();
    await screen.findByText('hist-q');
    expect(above('hist-q')).toBe(true);
    expect(below('hist-q')).toBe(true);
    expect(above('live-q')).toBe(true); // the seam: history's Ginu turn → the user's live turn
    expect(below('live-q')).toBe(false); // last
    expect(screen.getAllByRole('separator')).toHaveLength(3);
  });

  test('withTurnRules: pure shape', () => {
    const k = (type: string, key: string) => ({ type, key }) as never;
    const t = (bs: ReturnType<typeof k>[], more = false) => withTurnRules(bs, more).map((b) => b.type);
    expect(t([k('header', 'g'), k('you', 'u'), k('header', 'h')]))
      .toEqual(['header', 'rule', 'you', 'rule', 'header']);
    expect(t([k('you', 'u')])).toEqual(['you']);
    expect(t([k('header', 'g'), k('you', 'u')])).toEqual(['header', 'rule', 'you']);
    expect(t([k('you', 'u')], true)).toEqual(['you', 'rule']);
    expect(t([k('header', 'g'), k('claude-para', 'c')])).toEqual(['header', 'claude-para']);
  });
});
