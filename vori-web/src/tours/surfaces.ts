/**
 * Where each tourable surface lives (guided-tours design §1, "a
 * surface-to-route table beside content.ts"). Only surfaces a tour can
 * point at need a row; a step whose surface has none is skipped with a
 * logged note rather than guessed at.
 *
 * `phone` says whether the surface exists on a phone. Every surface does
 * now (mobile nav v2 reverses mobile-view R1), so every row is true; the
 * flag stays so a surface that genuinely cannot render on a phone can say
 * so, and its tour step is dropped rather than pointing at nothing.
 */

import type { InfoSurface } from '../infopanel/content';

export interface SurfacePlace {
  route: string;
  phone: boolean;
}

export const SURFACE_ROUTES: Partial<Record<InfoSurface, SurfacePlace>> = {
  home: { route: '/', phone: true },
  // The phone layout's own pages (phone layout v2 C5, C6). They are routes
  // on every width, so a desktop what's-new tour can still say what changed
  // on the phone; the ring simply finds no anchor there and the step is
  // spoken without one rather than dropped.
  live: { route: '/live', phone: true },
  library: { route: '/library', phone: true },
  attention: { route: '/attention', phone: true },
  'more-tab': { route: '/more', phone: true },
  agents: { route: '/agents', phone: true },
  tasks: { route: '/tasks', phone: true },
  'work-projects': { route: '/work/projects', phone: true },
  'work-products': { route: '/work/products', phone: true },
  'work-project': { route: '/work/projects', phone: true },
  'work-product': { route: '/work/products', phone: true },
  'work-stage': { route: '/work/projects', phone: true },
  memory: { route: '/memory', phone: true },
  extensions: { route: '/extensions', phone: true },
  shell: { route: '/shell', phone: true },
  appearance: { route: '/settings/appearance', phone: true },
  voice: { route: '/settings/voice', phone: true },
  shortcuts: { route: '/settings/shortcuts', phone: true },
  permissions: { route: '/settings/permissions', phone: true },
  profile: { route: '/settings/profile', phone: true },
  connections: { route: '/settings/connections', phone: true },
  engine: { route: '/settings/engine', phone: true },
  updates: { route: '/settings/updates', phone: true },
  help: { route: '/help', phone: true },
  'settings-data': { route: '/settings/data', phone: true },
};
