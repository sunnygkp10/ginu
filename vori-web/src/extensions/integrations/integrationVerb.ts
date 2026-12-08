/**
 * The Integrations screen's one write door (B3, `integrationsdoor`) —
 * `integration_verb`, the generic act `vori/session.py` wires straight
 * through to `on_ext` as `integration-<action>`, the SAME dispatch a
 * spoken `ext integration …` call uses. A form save and a voice edit are
 * validated identically because they are, literally, the same function
 * call. This is `workflowVerb.ts`'s shape, for the reason task 70 gives:
 * one act rather than one per sub-verb, so the two cannot drift.
 *
 * **Nothing here ever carries a credential value.** A create or an edit
 * declares credential SLOTS — `{key, env_var, required, hint}` — and the
 * server refuses a value under every spelling, whichever door it arrives
 * through. Filling a slot is a separate, paste-only action on the detail
 * modal that does not use this act.
 */
import { connection } from '../../connection/connection';

export interface IntegrationVerbResult {
  ok: boolean;
  message: string;
  item?: Record<string, unknown>;
}

function call(action: string,
              params: Record<string, unknown>): Promise<IntegrationVerbResult> {
  return new Promise((resolve) => {
    connection.act('integration_verb', { action, ...params }, (ok, why, data) => {
      const item = (data as { item?: Record<string, unknown> } | undefined)?.item;
      resolve({ ok, message: ok ? '' : why, item });
    });
  });
}

/** `fields` is a whole definition: `name`, `integration_kind`, `use_when`,
 *  the `mcp` block or `probe`/`repair`, `secrets`, `notes`. The slug is
 *  derived from the name server-side. */
export function integrationCreate(
  fields: Record<string, unknown>): Promise<IntegrationVerbResult> {
  return call('create', { fields });
}

/** A partial definition merged over the stored one. `slug` and
 *  `integration_kind` are both refused — the first is the item's identity,
 *  the second because an MCP server and a shell command share nothing but
 *  a name. */
export function integrationEdit(
  slug: string, patch: Record<string, unknown>): Promise<IntegrationVerbResult> {
  return call('edit', { slug, patch });
}

/** The definition only. The keychain entries its declarations pointed at
 *  survive it, by design — that delete is `secret clear`, deliberately
 *  separate, because a credential taken off the machine cannot be brought
 *  back by re-creating a file. */
export function integrationDelete(slug: string): Promise<IntegrationVerbResult> {
  return call('delete', { slug });
}

export function integrationEnable(
  slug: string, enabled: boolean): Promise<IntegrationVerbResult> {
  return call(enabled ? 'enable' : 'disable', { slug });
}
