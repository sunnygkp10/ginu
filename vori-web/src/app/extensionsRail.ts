/**
 * Where the rail's "Extensions" item goes (decision 1): the last-used
 * tab, except when nothing exists anywhere in the six areas yet, when a
 * new user needs to see the overview before picking one. `extensionsTab`
 * is `view.ts`'s existing last-selection persistence (already there,
 * unused until now) — this is the one place that reads it for routing.
 */
import type { ExtensionsSlice } from 'vori-types';

export function hasAnyExtensions(data: ExtensionsSlice): boolean {
  return (
    (data.agents?.length ?? 0) > 0 || (data.skills?.length ?? 0) > 0 || (data.triggers?.length ?? 0) > 0 ||
    (data.integrations?.length ?? 0) > 0 || (data.workflows?.length ?? 0) > 0 || (data.surfaces?.length ?? 0) > 0
  );
}

export function extensionsRailTo(data: ExtensionsSlice, lastTab: string): string {
  return hasAnyExtensions(data) ? `/extensions/${lastTab}` : '/extensions';
}
