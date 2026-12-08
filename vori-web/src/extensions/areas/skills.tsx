/**
 * Skills (`skillsui`, task 18) — the first Extensions area to go live.
 * Everything the app needs to route to and explain this area, in one
 * place: see areas/types.ts for why.
 */

import { SkillDetailScreen } from '../../screens/extensions/SkillDetailScreen';
import type { AreaRegistration } from './types';

export const skillsArea = {
  key: 'skills',
  infoSurface: 'extensions-skills',
  askPhrase: 'Can you walk me through skills?',
  docHeading: 'Skills',
  info: {
    title: 'Skills',
    markdown: `Reusable procedures any agent can run, like how you deploy.

- Each row is a name and a use-when line, which decides when it is found.
- Badges show products, **modified**, **update available** or **paused**.
- The active project's skills come first.
- To create, edit or delete one, ask Ginu.`,
  },
  routes: [
    { path: '/extensions/skills/:slug', element: <SkillDetailScreen /> },
  ],
  crumbs: [
    {
      path: '/extensions/skills/:slug',
      trail: (p) => [{ label: 'Extensions', to: '/extensions' },
                     { label: 'skills', to: '/extensions/skills' },
                     { label: p.slug ?? '' }],
    },
  ],
} satisfies AreaRegistration;
