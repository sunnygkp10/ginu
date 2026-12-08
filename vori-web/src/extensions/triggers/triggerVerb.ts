/**
 * The Triggers screen's one write door (`triggerdoor`) — `trigger_verb`,
 * the generic act `vori/session.py` wires straight through to `on_ext` as
 * `trigger-<action>`, the SAME dispatch a spoken `ext trigger …` call uses.
 * A form save and a voice edit are validated identically because they are,
 * literally, the same function call. This is `integrationVerb.ts`'s shape.
 */
import { connection } from '../../connection/connection';

export interface TriggerVerbResult {
  ok: boolean;
  message: string;
  item?: Record<string, unknown>;
}

function call(action: string,
              params: Record<string, unknown>): Promise<TriggerVerbResult> {
  return new Promise((resolve) => {
    connection.act('trigger_verb', { action, ...params }, (ok, why, data) => {
      const item = (data as { item?: Record<string, unknown> } | undefined)?.item;
      resolve({ ok, message: ok ? '' : why, item });
    });
  });
}

/** `fields` is a whole definition: `name`, `use_when`, `trigger_source`,
 *  `condition`, `action`, `products`. The slug is derived from the name
 *  server-side. */
export function triggerCreate(
  fields: Record<string, unknown>): Promise<TriggerVerbResult> {
  return call('create', { fields });
}

/** A partial definition merged over the stored one. `slug` is the item's
 *  identity and is refused. */
export function triggerEdit(
  slug: string, patch: Record<string, unknown>): Promise<TriggerVerbResult> {
  return call('edit', { slug, patch });
}

/** The definition only. */
export function triggerDelete(slug: string): Promise<TriggerVerbResult> {
  return call('delete', { slug });
}

export function triggerEnable(
  slug: string, enabled: boolean): Promise<TriggerVerbResult> {
  return call(enabled ? 'enable' : 'disable', { slug });
}

export function triggerPause(
  slug: string, reason?: string): Promise<TriggerVerbResult> {
  return call('pause', { slug, reason });
}
