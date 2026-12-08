/**
 * Triggers (`triggerui`, task 40; hooks copy added by task 46 `hookui`).
 * Everything the app needs to explain this area, in one place: see
 * areas/types.ts for why. There is no route or crumb to register here —
 * the list lives at `/extensions/triggers`, dispatched from
 * `ExtensionsScreen.tsx`'s own `:tab` switch the same way Integrations'
 * list is, and its detail is a modal (`TriggerDetailModal`), not a page.
 */

import type { AreaRegistration } from './types';

export const triggersArea = {
  key: 'triggers',
  infoSurface: 'extensions-triggers',
  askPhrase: 'How do triggers work?',
  docHeading: 'Extensions — Triggers',
  info: {
    title: 'Triggers',
    markdown: `Watch for something, check it cheaply, then act. You don't run them by hand.

- **when**: a schedule, a time, startup, a file change or a finished task.
- **then**: file a task, start a workflow, or call one verb.
- Each row says one thing: **Paused**, **Runs in 10h**, or **Failing**.
- **New trigger** creates one switched off unless you choose otherwise.`,
  },
  routes: [],
  crumbs: [],
} satisfies AreaRegistration;
