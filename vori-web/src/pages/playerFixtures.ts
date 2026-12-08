/**
 * One `session.player` slice per state, for the player's tests and for
 * driving the UI without a backend (see `drive-the-ui-without-a-backend`).
 * Shapes follow `PlayerSlot` / `RecordingPlayer.snapshot`: `t0` is the
 * recording time the sentence now playing started at, `t` is exact except
 * while playing.
 */

import type { PlayerSlot } from 'vori-types';

export const PLAYER_ID = 'pg-0123abcd';

const BASE: PlayerSlot = {
  id: PLAYER_ID, version: 1, state: 'idle', reason: '', i: 0, t0: 0, t: 0,
  duration: 120, chapter: 'intro', seq: 1,
};

export const playerFixtures: Record<PlayerSlot['state'], PlayerSlot> = {
  idle: { ...BASE },
  playing: { ...BASE, state: 'playing', i: 4, t0: 42, t: 43.5, chapter: 'how', seq: 7 },
  paused: { ...BASE, state: 'paused', reason: 'paused by request', i: 4, t0: 42, t: 45.25, chapter: 'how', seq: 8 },
  interrupted: { ...BASE, state: 'interrupted', reason: 'Ginu is answering', i: 4, t0: 42, t: 44, chapter: 'how', seq: 9 },
  ended: { ...BASE, state: 'ended', i: 12, t0: 118, t: 120, chapter: 'wrap', seq: 14 },
};

/** The chapters the fixtures' timeline carries (id, title, start seconds). */
export const chapterFixtures = [
  { id: 'intro', title: 'Intro', start: 0 },
  { id: 'how', title: 'How it works', start: 30 },
  { id: 'wrap', title: 'Wrap-up', start: 100 },
];
