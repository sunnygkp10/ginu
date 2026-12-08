/**
 * T8:
 * `conversation.history` loading, the exact seam by `seq`, the three new
 * mark kinds (`resumed`/`divider`/`unanswered`), `show earlier` paging,
 * and the `New conversation` control (act `conversation.fresh`).
 *
 * `connection.query`/`connection.command` are mocked rather than a real
 * socket — the same seam `nav.test.tsx` mocks `connection.setView`
 * through. `useLive`/`useWiredStore` are set to "live, and this server
 * serves `conversation.history`" so `useHistorySegment`'s own gate (the
 * wired-registry rule every `useServerQuery` caller follows) actually
 * lets the fetch through.
 */
import { act, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { renderWithProviders as render } from '../../testUtils';
import { useConversation } from '../../store/slices';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';
import { connection } from '../../connection/connection';
import { Conversation } from './Conversation';
import type { ConversationLine } from 'vori-types';

vi.mock('../../connection/connection', () => ({
  connection: { query: vi.fn(), command: vi.fn() },
}));

function seed(
  lines: ConversationLine[],
  conversation?: { id: string; started_at: number; resumed_at: number;
    previous: { id: string; started_at: number; ended_at: number; ended_how: string } | null },
) {
  useConversation.getState().apply(
    { lines, pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0,
      ...(conversation ? { conversation } : {}) },
    1,
  );
}

function renderConversation() {
  return render(<MemoryRouter><Conversation /></MemoryRouter>);
}

beforeEach(() => {
  seed([]);
  useLive.setState({ conn: 'live' });
  useWiredStore.setState({ queries: new Set(['conversation.history']) });
  // a safe universal fallback — most tests care about one conversation's
  // fetch and name it with `mockResolvedValueOnce`/`mockImplementation`;
  // without this, a segment neither test cares about (there are always
  // two: current AND previous) crashes on `.then()` of `undefined` the
  // moment its own effect fires.
  vi.mocked(connection.query).mockReset()
    .mockResolvedValue({ conv: '', turns: [], has_more: false, started_at: '' });
  vi.mocked(connection.command).mockReset();
});

afterEach(() => {
  vi.mocked(connection.query).mockReset();
  vi.mocked(connection.command).mockReset();
});

describe('conversation.history — loading the current conversation (§4.3)', () => {
  test('a resumed conversation renders its logged tail above the live buffer', async () => {
    vi.mocked(connection.query).mockResolvedValueOnce({
      conv: 'conv-a',
      turns: [{ seq: 0, at: '2026-09-29T08:00:00Z', who: 'user', text: '▌ robin  are you there?' }],
      has_more: false,
      started_at: '2026-09-29T08:00:00Z',
    });
    seed(
      [{ kind: 'resumed', text: 'Picked up where we left off.', at: 1790000000 }],
      { id: 'conv-a', started_at: 1000, resumed_at: 1790000000, previous: null },
    );

    renderConversation();

    expect(await screen.findByText('are you there?')).toBeInTheDocument();
    expect(connection.query).toHaveBeenCalledWith('conversation.history', { conv: 'conv-a' });
    // the mark that opened this boot still renders too — history and the
    // live buffer's own mark coexist, not one replacing the other
    expect(screen.getByText('Picked up where we left off.')).toBeInTheDocument();
  });

  test('an old backend that never claims the query renders nothing extra, never crashes', () => {
    seed([{ kind: 'you', text: '▌ robin  hello' }],
      { id: 'conv-a', started_at: 1000, resumed_at: 0, previous: null });
    useWiredStore.setState({ queries: new Set() });

    renderConversation();

    expect(screen.getByText('hello')).toBeInTheDocument();
    expect(connection.query).not.toHaveBeenCalled();
  });
});

describe('conversation.history — the exact seam by seq (§4.3)', () => {
  test('a history turn already tagged live is never rendered twice', async () => {
    vi.mocked(connection.query).mockResolvedValueOnce({
      conv: 'conv-a',
      turns: [
        { seq: 0, at: '2026-09-29T07:00:00Z', who: 'user', text: '▌ robin  earlier question' },
        { seq: 1, at: '2026-09-29T08:00:00Z', who: 'user', text: '▌ robin  the one already live' },
      ],
      has_more: false,
      started_at: '2026-09-29T07:00:00Z',
    });
    // the live buffer already carries seq 1 (VoiceSession._tag_live_seq) —
    // its history row must be suppressed, seq 0's must still show
    seed(
      [{ kind: 'you', text: '▌ robin  the one already live', seq: 1 }],
      { id: 'conv-a', started_at: 1000, resumed_at: 0, previous: null },
    );

    renderConversation();

    // the user's two turns across the seam read as one block under one label, and
    // the live one appears exactly once
    expect(await screen.findByText('earlier question the one already live')).toBeInTheDocument();
    expect(screen.getAllByText('▌ robin')).toHaveLength(1);
  });
});

describe('a new conversation is a blank canvas', () => {
  test('the previous conversation is not fetched or drawn above the divider', async () => {
    seed(
      [{ kind: 'divider', text: 'New conversation', at: 1790010000 }],
      { id: 'conv-a', started_at: 1790010000, resumed_at: 0,
        previous: { id: 'conv-prev', started_at: 0, ended_at: 1790009000, ended_how: 'fresh' } },
    );
    renderConversation();
    await act(async () => {});
    expect(connection.query).not.toHaveBeenCalledWith('conversation.history', { conv: 'conv-prev' });
    expect(screen.queryByText(/New conversation —/)).not.toBeInTheDocument();
  });

  test('live lines before the last divider are cleared; lines after it stay', () => {
    seed([
      { kind: 'you', text: '▌ robin  old question' },
      { kind: 'divider', text: 'New conversation', at: 1790010000 },
      { kind: 'you', text: '▌ robin  new question' },
    ]);
    renderConversation();
    expect(screen.queryByText('old question')).not.toBeInTheDocument();
    expect(screen.getByText('new question')).toBeInTheDocument();
  });

  test('a divider landing blanks a conversation already on screen', () => {
    seed([{ kind: 'you', text: '▌ robin  before the reset' }]);
    renderConversation();
    expect(screen.getByText('before the reset')).toBeInTheDocument();
    act(() => {
      seed([
        { kind: 'you', text: '▌ robin  before the reset' },
        { kind: 'divider', text: 'New conversation', at: 1790010000 },
      ]);
    });
    expect(screen.queryByText('before the reset')).not.toBeInTheDocument();
  });
});

describe('the new kinds render (§4.1)', () => {
  test('resumed carries a clock time', () => {
    seed([{ kind: 'resumed', text: 'Picked up where we left off.', at: 1790000000 }]);
    renderConversation();
    const row = screen.getByText('Picked up where we left off.').closest('div')!;
    expect(row.textContent).toMatch(/\d{1,2}:\d{2}/);
  });

  test('unanswered carries no clock at all — the user\'s own words are the content', () => {
    seed([{ kind: 'unanswered', text: 'Your last message didn’t get an answer: "hello?"' }]);
    renderConversation();
    const row = screen.getByText(/Your last message/).closest('div')!;
    expect(row.textContent).not.toMatch(/\d{1,2}:\d{2}/);
  });
});

describe('show earlier (§4.3)', () => {
  test('appears while has_more is true, and pages backward by seq on click', async () => {
    vi.mocked(connection.query).mockResolvedValueOnce({
      conv: 'conv-a',
      turns: [{ seq: 5, at: '2026-09-29T08:00:00Z', who: 'user', text: '▌ robin  page one' }],
      has_more: true,
      started_at: '2026-09-29T08:00:00Z',
    });
    seed([], { id: 'conv-a', started_at: 1000, resumed_at: 0, previous: null });
    renderConversation();

    const link = await screen.findByText('show earlier');
    vi.mocked(connection.query).mockResolvedValueOnce({
      conv: 'conv-a',
      turns: [{ seq: 4, at: '2026-09-29T07:00:00Z', who: 'user', text: '▌ robin  page two' }],
      has_more: false,
      started_at: '2026-09-29T07:00:00Z',
    });
    await act(async () => { link.click(); });

    expect(connection.query).toHaveBeenLastCalledWith('conversation.history', { conv: 'conv-a', before_seq: 5 });
    // consecutive `you` turns merge into one group (YouGroup, unchanged
    // regression from the existing suite) — prepended page first, oldest
    // to newest, exactly like the live transcript already reads
    expect(await screen.findByText('page two page one')).toBeInTheDocument();
    // has_more is now false — the link goes away, not stuck reading "loading…"
    await waitFor(() => expect(screen.queryByText('show earlier')).not.toBeInTheDocument());
  });
});

describe('New conversation (§4.2, act conversation.fresh)', () => {
  test('fires the act and disables until the conversation id actually changes', async () => {
    seed([], { id: 'conv-a', started_at: 1000, resumed_at: 0, previous: null });
    let ack: ((ok: boolean, why: string, data: unknown) => void) | undefined;
    vi.mocked(connection.command).mockImplementation((_name, _params, onAck) => {
      ack = onAck;
      return 'r-1';
    });

    renderConversation();
    const button = screen.getByRole('button', { name: 'Start a new conversation' });
    await act(async () => { button.click(); });

    expect(connection.command).toHaveBeenCalledWith('conversation.fresh', {}, expect.any(Function));
    expect(button).toBeDisabled();

    // the act acks {ok: true, pending: true} — still disabled until install
    act(() => { ack?.(true, '', { pending: true }); });
    expect(button).toBeDisabled();

    // install completes: the divider lands, conversation.id changes
    act(() => {
      seed(
        [{ kind: 'divider', text: 'New conversation', at: 1790020000 }],
        { id: 'conv-b', started_at: 1790020000, resumed_at: 0,
          previous: { id: 'conv-a', started_at: 1000, ended_at: 1790020000, ended_how: 'fresh' } },
      );
    });
    expect(button).not.toBeDisabled();
  });

  test('a failed act re-enables the button rather than sticking on "pending" forever', async () => {
    seed([], { id: 'conv-a', started_at: 1000, resumed_at: 0, previous: null });
    vi.mocked(connection.command).mockImplementation((_name, _params, onAck) => {
      onAck?.(false, 'not connected', undefined);
      return 'r-1';
    });

    renderConversation();
    const button = screen.getByRole('button', { name: 'Start a new conversation' });
    await act(async () => { button.click(); });

    expect(button).not.toBeDisabled();
  });
});

describe('the header row — earlier conversations (§4.2)', () => {
  test('hidden on the very first conversation, with nothing earlier at all', () => {
    seed([], { id: 'conv-a', started_at: 1000, resumed_at: 0, previous: null });
    renderConversation();
    expect(screen.queryByRole('button', { name: 'Past conversations' })).not.toBeInTheDocument();
  });

  test('shown once a previous conversation exists', () => {
    seed([], {
      id: 'conv-a', started_at: 1000, resumed_at: 0,
      previous: { id: 'conv-prev', started_at: 0, ended_at: 900, ended_how: 'window' },
    });
    renderConversation();
    const button = screen.getByRole('button', { name: 'Past conversations' });
    expect(button).toHaveTextContent('History');
    expect(screen.getByRole('button', { name: 'Start a new conversation' })).toHaveTextContent('New');
  });
});
