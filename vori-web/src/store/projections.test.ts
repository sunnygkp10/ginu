/**
 * The bell and the nav count read a projection slice when the server serves
 * it and the full `agents` slice when it does not (design §6). Each test
 * puts a different record in each slice so the answer says which one it read.
 */
import { renderHook, act } from '@testing-library/react';
import { beforeEach, describe, expect, test } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { useStageItems, useStageReady } from '../attention/stage';
import { useRunningCount } from './projections';
import { useAgents, useAgentsLive, useAgentsNews, useAttention, useExtActivity, usePermissions } from './slices';
import { useWiredStore } from './wired';

const rec = (over: Partial<AgentRecord>): AgentRecord => ({
  label: 'x', title: 'X', status: 'blocked', updated_at: 100, needs_you: true, ...over,
}) as AgentRecord;

function hello(slices: string[]) {
  act(() => useWiredStore.getState().setFromHello(
    Object.fromEntries(slices.map((s) => [s, 1])), [], [], undefined, [],
  ));
}

beforeEach(() => {
  useWiredStore.setState({ ready: false, slices: new Set() });
  useAgents.setState({ data: { agents: {}, scratchpad: {} }, version: -1, gap: false });
  useAgentsNews.setState({ data: { agents: {} }, version: -1, gap: false });
  useAgentsLive.setState({ data: { agents: {} }, version: -1, gap: false });
});

describe('bell from agents_news', () => {
  test('served: reads agents_news, ignores agents', () => {
    useAgents.setState({ data: { agents: { a: rec({ label: 'a' }) }, scratchpad: {} } });
    useAgentsNews.setState({ data: { agents: { n: rec({ label: 'n' }) } } });
    hello(['agents', 'agents_news']);
    const { result } = renderHook(() => useStageItems());
    expect(result.current.items.map((i) => i.taskLabel)).toEqual(['n']);
  });

  test('absent from root: falls back to agents', () => {
    useAgents.setState({ data: { agents: { a: rec({ label: 'a' }) }, scratchpad: {} } });
    useAgentsNews.setState({ data: { agents: { n: rec({ label: 'n' }) } } });
    hello(['agents']);
    const { result } = renderHook(() => useStageItems());
    expect(result.current.items.map((i) => i.taskLabel)).toEqual(['a']);
  });

  test('before any hello: falls back to agents', () => {
    useAgents.setState({ data: { agents: { a: rec({ label: 'a' }) }, scratchpad: {} } });
    const { result } = renderHook(() => useStageItems());
    expect(result.current.items.map((i) => i.taskLabel)).toEqual(['a']);
  });

  test('a blocked row in agents_news reaches the bell as an answer card', () => {
    useAgentsNews.setState({ data: { agents: {
      b: rec({ label: 'b', status: 'blocked', question: 'which?', blocked_since: 5 }),
    } } });
    hello(['agents_news']);
    const { result } = renderHook(() => useStageItems());
    expect(result.current.items[0]).toMatchObject({ kind: 'answer', gate: 'blocked', taskLabel: 'b' });
  });

  test('ready waits on the slice the bell actually reads', () => {
    const ok = { version: 3, gap: false };
    useAgents.setState({ ...ok });
    usePermissions.setState({ ...ok });
    useAttention.setState({ ...ok });
    useExtActivity.setState({ ...ok });
    hello(['agents', 'agents_news']);
    const { result } = renderHook(() => useStageReady());
    expect(result.current).toBe(false);            // agents_news not yet held
    act(() => useAgentsNews.setState({ ...ok }));
    expect(result.current).toBe(true);
    useWiredStore.setState({ slices: new Set(['agents']) });
    const fallback = renderHook(() => useStageReady());
    expect(fallback.result.current).toBe(true);    // reads agents, which is held
  });
});

describe('nav running count from agents_live', () => {
  test('served: counts agents_live, ignores agents', () => {
    useAgents.setState({ data: { agents: {
      a: rec({ label: 'a', status: 'running' }), b: rec({ label: 'b', status: 'running' }),
    }, scratchpad: {} } });
    useAgentsLive.setState({ data: { agents: { c: rec({ label: 'c', status: 'running' }) } } });
    hello(['agents', 'agents_live']);
    const { result } = renderHook(() => useRunningCount());
    expect(result.current).toBe(1);
  });

  test('absent from root: counts agents, only running statuses', () => {
    useAgents.setState({ data: { agents: {
      a: rec({ label: 'a', status: 'running' }), b: rec({ label: 'b', status: 'finished' }),
      c: rec({ label: 'c', status: 'blocked' }),
    }, scratchpad: {} } });
    hello(['agents']);
    const { result } = renderHook(() => useRunningCount());
    expect(result.current).toBe(2);
  });
});

describe('bell with a server that publishes items', () => {
  const item = (id: string, kind: string, action: string) => ({
    id, action, kind, why: '', ref: '', goal_kind: '', goal_id: '', source_kind: 'lane', source_id: 'r',
    parts: [], n_parts: 0, done_when: 'manual', due_at: 0, not_before: 0, facts: {}, state: 'open',
    raised_at: 1, seen_at: 0, closed_at: 0, closed_by: '', closed_note: '',
  });
  const publish = (items: unknown[]) => act(() => useAttention.setState({
    data: { ...useAttention.getState().data, items } as never, version: 3, gap: false,
  }));

  test('the count is how many items the server sent, and a failed lane in agents adds none', () => {
    useAgents.setState({ data: { agents: { a: rec({ label: 'a', status: 'failed' }) }, scratchpad: {} } });
    publish([item('att_1', 'review', 'Review x'), item('att_2', 'do', 'Call the bank')]);
    const { result } = renderHook(() => useStageItems());
    expect(result.current.count).toBe(2);
    expect(result.current.items.map((i) => i.text)).toEqual(['Review x', 'Call the bank']);
  });

  test('ready does not wait on the registry once items are served', () => {
    const ok = { version: 3, gap: false };
    usePermissions.setState({ ...ok });
    publish([]);
    hello(['agents', 'agents_news']);
    const { result } = renderHook(() => useStageReady());
    expect(result.current).toBe(true);
  });
});
