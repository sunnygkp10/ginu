/**
 * The two-level keyed diff, client side (state-sync design §3.2).
 *
 * The exact twin of `vori/state/diff.py`, tested against the same fixture
 * set in `vori-types/fixtures/diff/`. A diff the two sides disagree about
 * is a silently corrupted screen rather than an error anyone would see, so
 * the fixtures are the contract and neither implementation is allowed to
 * be the one that is right.
 *
 * `applyDiff` is the half that runs in production here — the client never
 * computes a diff, it only applies one — but `diffSections` ships anyway
 * because the fixtures test both directions and a one-sided test would
 * only prove the applier agrees with itself.
 */

/** The wire sections. All optional; an empty section is never sent. */
export interface DiffSections {
  /** level-2 adds and changes: `{field: {key: value}}` */
  set?: Record<string, Record<string, unknown>>;
  /** level-2 removals: `{field: [key, …]}` */
  del?: Record<string, string[]>;
  /** level-1 fields replaced whole */
  replace?: Record<string, unknown>;
  /** level-1 fields that went away — see the Python module on why this
   *  exists and why it should never fire against a schema slice */
  drop?: string[];
  /** the bounded-log rule; `drop_head` applies first, then `edit`
   *  (`{index: item}`, indexed in the retained list), then `append` */
  list?: Record<string, ListOp>;
}

export interface ListOp {
  drop_head?: number;
  append?: unknown[];
  edit?: Record<string, unknown>;
}

/** `null` when nothing changed, `'full'` when the change needs the whole
 *  slice, otherwise the sections. */
export type DiffResult = DiffSections | null | 'full';

const SECTION_KEYS = ['set', 'del', 'replace', 'drop', 'list'] as const;

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

/**
 * Deep equality over JSON-shaped values. Python's `!=` on the deep-copied
 * snapshot is what the server compares with, and this is the same test:
 * key order never matters on either side, and `undefined` cannot occur
 * because everything here came off the wire as JSON.
 */
export function deepEqual(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i += 1) if (!deepEqual(a[i], b[i])) return false;
    return true;
  }
  if (isPlainObject(a) && isPlainObject(b)) {
    const ka = Object.keys(a);
    const kb = Object.keys(b);
    if (ka.length !== kb.length) return false;
    for (const k of ka) {
      if (!Object.prototype.hasOwnProperty.call(b, k)) return false;
      if (!deepEqual(a[k], b[k])) return false;
    }
    return true;
  }
  return false;
}

/**
 * The bounded-log rule: the smallest `k ≥ 0` for which `next` starts with
 * `prev.slice(k)`, or null when none does. `k === prev.length` is not a
 * match on purpose — it is a replace wearing a costume.
 */
function listOp(prev: unknown[], next: unknown[]): ListOp | null {
  for (let k = 0; k < prev.length; k += 1) {
    const tail = prev.slice(k);
    if (deepEqual(next.slice(0, tail.length), tail)) {
      return { drop_head: k, append: next.slice(tail.length) };
    }
  }
  // Second rule, as in diff.py: the smallest k whose retained tail matches
  // `next` except at no more than a quarter of its positions — a record
  // changed in place — carried as `edit`, `{index: item}`.
  for (let k = 0; k < prev.length; k += 1) {
    const kept = prev.length - k;
    const allowed = Math.floor(kept / 4);
    if (allowed < 1 || next.length < kept) continue;
    const edit: Record<string, unknown> = {};
    let count = 0;
    let fits = true;
    for (let i = 0; i < kept; i += 1) {
      if (!deepEqual(prev[k + i], next[i])) {
        if (count === allowed) {
          fits = false;
          break;
        }
        edit[String(i)] = next[i];
        count += 1;
      }
    }
    if (fits) return { drop_head: k, append: next.slice(kept), edit };
  }
  return null;
}

export function diffSections(
  old: Record<string, unknown>,
  next: Record<string, unknown>,
): DiffResult {
  if (!isPlainObject(old) || !isPlainObject(next)) return 'full';

  const set: Record<string, Record<string, unknown>> = {};
  const del: Record<string, string[]> = {};
  const replace: Record<string, unknown> = {};
  const drop: string[] = [];
  const lists: Record<string, ListOp> = {};

  for (const [field, newValue] of Object.entries(next)) {
    if (!Object.prototype.hasOwnProperty.call(old, field)) {
      replace[field] = newValue;
      continue;
    }
    const oldValue = old[field];
    if (deepEqual(oldValue, newValue)) continue;
    if (isPlainObject(oldValue) && isPlainObject(newValue)) {
      const changed: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(newValue)) {
        if (!Object.prototype.hasOwnProperty.call(oldValue, k) || !deepEqual(oldValue[k], v)) {
          changed[k] = v;
        }
      }
      const removed = Object.keys(oldValue).filter(
        (k) => !Object.prototype.hasOwnProperty.call(newValue, k));
      if (Object.keys(changed).length) set[field] = changed;
      if (removed.length) del[field] = removed;
      continue;
    }
    if (Array.isArray(oldValue) && Array.isArray(newValue)) {
      const op = listOp(oldValue, newValue);
      if (op) lists[field] = op;
      else replace[field] = newValue;
      continue;
    }
    replace[field] = newValue;
  }

  for (const field of Object.keys(old)) {
    if (!Object.prototype.hasOwnProperty.call(next, field)) drop.push(field);
  }

  const patch: DiffSections = {};
  if (Object.keys(set).length) patch.set = set;
  if (Object.keys(del).length) patch.del = del;
  if (Object.keys(replace).length) patch.replace = replace;
  if (drop.length) patch.drop = drop.sort();
  if (Object.keys(lists).length) patch.list = lists;
  return Object.keys(patch).length ? patch : null;
}

/**
 * The patch, onto held data, producing a new object.
 *
 * New object identities ONLY along the changed path: unchanged entities
 * keep reference equality, so a Zustand selector over one agent record
 * does not re-render because a different record moved. Today's full-slice
 * replace re-renders every row on every patch; this is the side benefit
 * that comes free with the bytes.
 *
 * Idempotent at level 2, which is what makes design §3.4's `held >= from`
 * rule correct rather than merely lenient.
 */
export function applyDiff<T extends Record<string, unknown>>(data: T, patch: DiffSections): T {
  const out: Record<string, unknown> = { ...data };
  for (const [field, value] of Object.entries(patch.replace ?? {})) {
    out[field] = value;
  }
  for (const field of patch.drop ?? []) {
    delete out[field];
  }
  for (const [field, entries] of Object.entries(patch.set ?? {})) {
    const base = out[field];
    out[field] = { ...(isPlainObject(base) ? base : {}), ...entries };
  }
  for (const [field, keys] of Object.entries(patch.del ?? {})) {
    const base = out[field];
    if (!isPlainObject(base)) continue;
    const target = { ...base };
    for (const key of keys) delete target[key];
    out[field] = target;
  }
  for (const [field, op] of Object.entries(patch.list ?? {})) {
    const base = out[field];
    const current = Array.isArray(base) ? base : [];
    const kept = current.slice(op.drop_head ?? 0);
    for (const [index, item] of Object.entries(op.edit ?? {})) {
      const i = Number(index);
      if (i >= 0 && i < kept.length) kept[i] = item;
    }
    out[field] = [...kept, ...(op.append ?? [])];
  }
  return out as T;
}

/** Just the diff sections of a wire frame — the frame carries `type`,
 *  `slice`, `from` and `version` alongside them, and `applyDiff` must not
 *  see those. */
export function sectionsOf(frame: Record<string, unknown>): DiffSections {
  const out: Record<string, unknown> = {};
  for (const k of SECTION_KEYS) {
    if (frame[k] !== undefined) out[k] = frame[k];
  }
  return out as DiffSections;
}

/** A patch frame carrying a diff rather than a whole slice. `from` absent
 *  IS the definition of a full replacement (design §3.3): it is the one
 *  field an old server never sends and an old client never reads. */
export function isDiffFrame(frame: { from?: number }): boolean {
  return frame.from !== undefined && frame.from !== null;
}
