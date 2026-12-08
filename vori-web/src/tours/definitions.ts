/**
 * The tours themselves. A future release adds a definition here (or, for
 * what's-new, a tag on a CHANGELOG bullet) and no code.
 *
 * First-run walks the screens a new person most needs to find, in the
 * order they would meet them. Every step reads its words from the
 * surface's info panel (`from: 'info'`), so editing a panel edits the tour.
 */

import type { Tour } from './types';

export const FIRST_RUN: Tour = {
  id: 'first-run',
  kind: 'first-run',
  title: 'Tour of Ginu',
  steps: [
    { id: 'home', target: { surface: 'home' }, copy: { from: 'info' } },
    { id: 'agents', target: { surface: 'agents' }, copy: { from: 'info' } },
    { id: 'tasks', target: { surface: 'tasks' }, copy: { from: 'info' } },
    { id: 'work', target: { surface: 'work-projects' }, copy: { from: 'info' } },
    { id: 'memory', target: { surface: 'memory' }, copy: { from: 'info' } },
    { id: 'extensions', target: { surface: 'extensions' }, copy: { from: 'info' } },
    { id: 'voice', target: { surface: 'voice' }, copy: { from: 'info' } },
    { id: 'permissions', target: { surface: 'permissions' }, copy: { from: 'info' } },
    { id: 'updates', target: { surface: 'updates' }, copy: { from: 'info' }, ask: 'continue' },
  ],
};

/** Every hand-written tour, by id. What's-new tours are built from the
 *  CHANGELOG at run time (whatsNew.ts) and are not listed here. */
export const TOURS: Record<string, Tour> = {
  [FIRST_RUN.id]: FIRST_RUN,
};
