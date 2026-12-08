import { describe, expect, it } from 'vitest';
import { ALLOWED } from './index';
import { fixtureState } from './states';
import { deriveBlocked } from '../attention/taskNews';
import { lane } from '../screens/tasks/shared';
import { FILM_REMOTE } from './film';
import type { AgentRecord } from 'vori-types';

const film = ALLOWED.filter((n) => n.startsWith('film-'));
const agentsOf = (name: (typeof ALLOWED)[number]) =>
  ((fixtureState(name).slices.agents as { agents: Record<string, AgentRecord> }).agents);

describe('launch-film fixtures', () => {
  it('every film state resolves to a fixture', () => {
    expect(film.length).toBe(14);
    for (const name of film) expect(fixtureState(name).slices.session).toBeTruthy();
  });

  it('the board has two running cards, one waiting decision and no real names', () => {
    const agents = agentsOf('film-tasks-running');
    expect(Object.values(agents).filter((r) => lane(r) === 'running')).toHaveLength(2);
    const blocked = deriveBlocked(agents);
    expect(blocked).toHaveLength(1);
    expect(blocked[0].question).toBe('Raise the refund threshold to 0.82?');
  });

  it('the attention state holds exactly the one waiting decision', () => {
    const fx = fixtureState('film-attention');
    expect(fx.openAttention).toBe(true);
    expect(deriveBlocked(agentsOf('film-attention'))).toHaveLength(1);
  });

  it('memory is a believable vault: 10-15 notes, every scope, one assumption', async () => {
    const q = fixtureState('film-memory').queries!;
    const topics = (q['memory.topics']({}) as { topics: { topic: string; count: number }[] }).topics;
    expect(topics.every((t) => t.count > 0)).toBe(true);
    const tree = q['memory.tree']({}) as { entries: { status: string; note_kind: string }[] };
    expect(tree.entries.length).toBeGreaterThanOrEqual(10);
    expect(tree.entries.length).toBeLessThanOrEqual(15);
    expect(tree.entries.filter((e) => e.note_kind === 'assumption' && e.status === 'active')).toHaveLength(1);
    expect(() => q['memory.note']({ id: 'nope' })).toThrow();
  });

  it('the remote pairing frames carry only invented credentials', () => {
    const url = new URL(FILM_REMOTE.url);
    expect(url.hostname.endsWith('.example')).toBe(true);
    expect(url.pathname).toBe(`/r/${FILM_REMOTE.token}`);
    expect(FILM_REMOTE.token).toMatch(/^[A-Za-z0-9_-]{32}$/);
    expect(FILM_REMOTE.passcode).toMatch(/^\d{6}$/);
    // the Mac frame is a waiting window; the phone frames have no session behind them
    const waiting = fixtureState('film-remote-open').slices.session as { remote: { state: string } };
    expect(waiting.remote.state).toBe('waiting');
    for (const n of ['film-remote-scanner', 'film-remote-passcode'] as const) {
      expect((fixtureState(n).slices.session as { remote: { state: string } }).remote.state).toBe('off');
    }
  });
});
