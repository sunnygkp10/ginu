/**
 * htmlpad task 1.9 — a page shown on a turn comes back from
 * `conversation.history` as its stub; clicking the stub re-pushes it and
 * the scratchpad mounts the page frame for that id.
 */
import { fireEvent, render as plainRender, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import type { Component } from 'vori-types';
import { renderWithProviders as render } from '../testUtils';
import { useConversation } from '../store/slices';
import { useLive } from '../store/live';
import { useWiredStore } from '../store/wired';
import { connection } from '../connection/connection';
import { Conversation } from '../screens/home/Conversation';
import { useGlobalScratchpad } from '../scratchpad/occupant';
import { ComponentRenderer } from '../scratchpad/renderers';

vi.mock('../connection/connection', () => ({
  connection: { query: vi.fn(), command: vi.fn() },
}));
const fetched: Array<[string, number]> = [];
vi.mock('./pageSource', () => ({
  fetchPage: (id: string, v: number) => { fetched.push([id, v]); return new Promise(() => {}); },
}));

const PAGE: Component = {
  type: 'page', page: 'p-0123abcd', version: 1, title: 'Review: token refresh',
  text: '# Review: token refresh\n\n## Summary',
};

beforeEach(() => {
  fetched.length = 0;
  useGlobalScratchpad.getState().clear();
  useConversation.getState().apply(
    { lines: [], pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0,
      conversation: { id: 'conv-a', started_at: 1000, resumed_at: 1790000000, previous: null } },
    1,
  );
  useLive.setState({ conn: 'live' });
  useWiredStore.setState({ queries: new Set(['conversation.history']) });
  vi.mocked(connection.query).mockReset().mockImplementation(async (_name, params) => (
    (params as { conv?: string }).conv === 'conv-a'
      ? {
        conv: 'conv-a',
        turns: [
          { seq: 0, at: '2026-11-12T08:00:00Z', who: 'user', text: '▌ robin  review the token change' },
          { seq: 1, at: '2026-11-12T08:00:05Z', who: 'vori', text: '▌ Ginu\n  Here is the review.', components: [PAGE] },
        ],
        has_more: false,
        started_at: '2026-11-12T08:00:00Z',
      }
      : { conv: '', turns: [], has_more: false, started_at: '' }));
});
afterEach(() => vi.mocked(connection.query).mockReset());

describe('a page stub from history', () => {
  test('renders as a stub and, clicked, mounts the page frame for its id', async () => {
    render(<MemoryRouter><Conversation /></MemoryRouter>);
    const stub = await screen.findByRole('button', { name: /page · Review: token refresh/ });
    fireEvent.click(stub);
    const pushed = useGlobalScratchpad.getState().obj;
    expect(pushed).toMatchObject({ type: 'page', page: 'p-0123abcd', version: 1 });
    const { container } = plainRender(<ComponentRenderer obj={pushed!} />);
    await vi.waitFor(() => expect(container.querySelector('[data-page-frame]')).not.toBeNull());
    expect(fetched).toContainEqual(['p-0123abcd', 1]);
  });
});
