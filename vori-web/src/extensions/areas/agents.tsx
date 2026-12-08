/**
 * Agents (`agentsread`, task 13) — the Extensions area for vault-stored
 * agent definitions, distinct from the top-level `/agents` running-worker
 * monitor. Everything the app needs to route to and explain this area,
 * in one place: see areas/types.ts for why.
 */

import { AgentDetailScreen } from '../../screens/extensions/AgentDetailScreen';
import { AgentNewScreen } from '../../screens/extensions/AgentNewScreen';
import type { AreaRegistration } from './types';

export const agentsArea = {
  key: 'agents',
  infoSurface: 'extensions-agents',
  askPhrase: 'How do agent definitions work?',
  docHeading: 'Extensions — Agents',
  info: {
    title: 'Agents',
    markdown: `Roles a worker can take: instructions, tier, tools and when to use it.

- **Ginu's team** is six built-ins; you can rename and reword them.
- Only a \`read_only\` mandate is enforced by the permission gate.
- **Permissions ceiling** keeps one agent below your own mode.
- **Model override** gives one agent its own engine and model.`,
  },
  routes: [
    { path: '/extensions/agents/new', element: <AgentNewScreen /> },
    { path: '/extensions/agents/:slug', element: <AgentDetailScreen /> },
  ],
  crumbs: [
    {
      path: '/extensions/agents/new',
      trail: () => [{ label: 'Extensions', to: '/extensions' },
                    { label: 'agents', to: '/extensions/agents' },
                    { label: 'new' }],
    },
    {
      path: '/extensions/agents/:slug',
      trail: (p) => [{ label: 'Extensions', to: '/extensions' },
                     { label: 'agents', to: '/extensions/agents' },
                     { label: p.slug ?? '' }],
    },
  ],
} satisfies AreaRegistration;
