/**
 * The shape a per-area registration file exports (see areas/index.ts).
 * An area declares its routes, its breadcrumb trails and its info-panel
 * entry in one object, in one file it owns — App.tsx, crumbs.tsx and
 * infopanel/content.ts read the registry instead of listing areas by
 * hand, so a new area is one file plus one import, not an edit to three
 * shared files three branches can collide on at once.
 */

import type { ReactElement } from 'react';

export interface Crumb {
  label: string;
  to?: string; // absent on the leaf
}

export interface CrumbRoute {
  path: string;
  trail: (params: Record<string, string | undefined>) => Crumb[];
}

export interface AreaRoute {
  path: string;
  element: ReactElement;
}

export interface InfoEntry {
  title: string;
  markdown: string;
}

export interface AreaRegistration {
  /** the `/extensions/:tab` value this area answers to */
  key: string;
  /** the InfoSurface key its info-panel entry is filed under */
  infoSurface: string;
  /** the `## Heading` this area's copy lives under in docs/info-panel-copy.md */
  docHeading: string;
  info: InfoEntry;
  /** what this area's info panel's Ask vori button says (infopanel/askPhrases.ts):
   *  a natural question naming the thing, never the product */
  askPhrase: string;
  routes: AreaRoute[];
  crumbs: CrumbRoute[];
}
