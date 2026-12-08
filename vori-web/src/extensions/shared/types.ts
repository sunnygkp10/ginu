/**
 * The shape every Extensions area's list/detail views hand to the shared
 * kit (extshell brief) — the common envelope fields from the (not yet
 * landed) `vori/extensions/envelope.py`, snake_case to match the wire
 * shape every other slice already uses (see AgentRecord in
 * vori-types/src/schema.ts). `modified`/`update_available` are
 * area-computed, not envelope fields themselves — `is_modified()` returns
 * `null` when there is no `source` to compare against, and that third
 * state must never collapse into `false`.
 */
export interface ExtensionSummary {
  kind: string;
  slug: string;
  name: string;
  use_when: string;
  enabled: boolean;
  system: boolean;
  products: string[];
  modified: boolean | null;
  update_available: boolean;
}
