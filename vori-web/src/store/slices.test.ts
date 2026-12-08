/**
 * `apply()`'s opt-in schema-default merge (graceful-failure audit §1 #11):
 * a field named in a slice's `safeDefaults` list gets the schema default
 * when a full replacement omits it — for `machine.mic_permission`
 * specifically, whose own default (`{state: 'unknown', hint: ''}`) IS the
 * honest "not reported" reading (its own comment in slices.ts says so, and
 * it's what let `Landing.tsx:81`'s unguarded `micPermission.state` crash
 * against an older engine that never heard of the field at all).
 *
 * Every other field, on every other slice, is deliberately NOT in that
 * list and keeps today's behaviour: an omitted field stays `undefined`,
 * not a manufactured default — the no-fake-data rule §7 two existing
 * tests already hold (Engine.test.tsx's "an older backend with no
 * audio_health key at all reads as not reported, not a crash", Voice
 * .test.tsx's "unreported settings stay unreported instead of claiming a
 * default selection"). A blanket merge across every field broke both.
 */
import { describe, expect, test } from 'vitest';
import { useMachine } from './slices';

const BASE = useMachine.getState().data;

describe('mic_permission defaults onto a full replacement that omits it', () => {
  test('an older backend that never sends mic_permission reads as unknown, not undefined', () => {
    const { mic_permission: _drop, ...withoutMicPermission } = BASE;
    useMachine.getState().apply(withoutMicPermission as typeof BASE, 1);
    // RED PROOF: remove the `safeDefaults` merge loop from `apply` in
    // store/slices.ts (or drop `['mic_permission']` from `useMachine`'s
    // own call) and this becomes `undefined` — the exact shape of the
    // crash `Landing.tsx`'s unguarded `micPermission.state` hit.
    expect(useMachine.getState().data.mic_permission).toEqual({ state: 'unknown', hint: '' });
  });

  test('a field the server does send still overrides the default', () => {
    useMachine.getState().apply({ ...BASE, mic_permission: { state: 'granted', hint: '' } }, 2);
    expect(useMachine.getState().data.mic_permission).toEqual({ state: 'granted', hint: '' });
  });

  test('a field with no opt-in stays undefined when omitted, exactly as before the fix', () => {
    const { audio_health: _drop, ...withoutAudioHealth } = BASE;
    useMachine.getState().apply(withoutAudioHealth as typeof BASE, 3);
    expect(useMachine.getState().data.audio_health).toBeUndefined();
  });
});
