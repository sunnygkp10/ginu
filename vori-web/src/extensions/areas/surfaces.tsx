/**
 * Surfaces (`surfaceui`, task 24). Everything the app needs to route to
 * and explain this area, in one place: see areas/types.ts for why.
 */

import { SurfaceDesigner } from '../surfaces/SurfaceDesigner';
import { SurfaceDetailScreen } from '../surfaces/SurfaceDetailScreen';
import type { AreaRegistration } from './types';

export const surfacesArea = {
  key: 'surfaces',
  infoSurface: 'extensions-surfaces',
  askPhrase: 'What are surfaces, and how do I make one?',
  docHeading: 'Extensions — Surfaces',
  info: {
    title: 'Surfaces',
    markdown: `Small named templates Ginu fills with data and shows in the scratchpad.

- You make and change one by talking to Ginu; there is no editor.
- The detail page shows the source above a live preview.
- The **designer** beside it refines one while the preview updates.
- A phone glyph or warning triangle flags a problem; neither blocks use.`,
  },
  routes: [
    { path: '/extensions/surfaces/:slug/design', element: <SurfaceDesigner /> },
    { path: '/extensions/surfaces/:slug', element: <SurfaceDetailScreen /> },
  ],
  crumbs: [
    {
      // same shape as /work/:child/:slug: the list's own selection carries
      // the item, the crumb stays at the tab
      path: '/extensions/surfaces/:slug/design',
      trail: () => [{ label: 'Extensions', to: '/extensions' },
                    { label: 'surfaces', to: '/extensions/surfaces' }],
    },
    {
      path: '/extensions/surfaces/:slug',
      trail: () => [{ label: 'Extensions', to: '/extensions' },
                    { label: 'surfaces', to: '/extensions/surfaces' }],
    },
  ],
} satisfies AreaRegistration;
