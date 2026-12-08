/**
 * The Extensions-area registry. App.tsx, crumbs.tsx and
 * infopanel/content.ts read this instead of listing areas by hand —
 * adding an area is adding one file beside these and one import line
 * below, not an edit to three shared files three branches can collide
 * on at once (see areas/types.ts).
 */

import { skillsArea } from './skills';
import { surfacesArea } from './surfaces';
import { agentsArea } from './agents';
import { integrationsArea } from './integrations';
import { triggersArea } from './triggers';
import { workflowsArea } from './workflows';

export const AREAS = [skillsArea, surfacesArea, agentsArea, integrationsArea, triggersArea, workflowsArea];

export type { AreaRegistration, Crumb, CrumbRoute, AreaRoute, InfoEntry } from './types';
