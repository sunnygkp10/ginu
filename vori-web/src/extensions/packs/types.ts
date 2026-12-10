/**
 * The wire shapes `packs.py` hands the browser (packsui, task 32) —
 * `ext.pack_export_picker`'s groups, and `ext.pack_install_plan`'s rows.
 * Kept local to this directory rather than in `vori-types/schema.ts`
 * because these are query/command payloads, not pushed slice state.
 */

/** One item in the export picker, already told whether a secret-lint hit
 *  struck it — `checked` is forced `false` on a struck row, same as
 *  `export_plan()` itself would decide. */
export interface ExportPickerItem {
  kind: string;
  slug: string;
  name: string;
  checked: boolean;
  bytes: number;
  secret_reason: string;
}

export interface ExportPickerGroup {
  kind: string;
  items: ExportPickerItem[];
}

/** One `install.plan()` row, serialized (`packs.install_plan_preview`).
 *  `options` is empty unless `asks` is true. */
export interface InstallPlanRow {
  ref: string;
  kind: string;
  slug: string;
  name: string;
  verdict: 'new' | 'identical' | 'differs' | 'differs-modified' | 'refused';
  asks: boolean;
  reason: string;
  diff: string;
  options: Array<{ id: string; label: string; detail: string }>;
  /** Every shell command the item would run here, word for word. */
  runs?: string[];
}

export interface InstallPlan {
  rows: InstallPlanRow[];
  bulk_offer: boolean;
  summary: string;
}

/** A parsed `vori.pack` bundle — enough of its shape for the install flow
 *  to send back to `ext.pack_install_plan`/`ext.pack_install` untouched. */
export interface PackDoc {
  format: string;
  schema_version: number;
  name: string;
  slug: string;
  description?: string;
  items: unknown[];
  requires?: unknown[];
  [k: string]: unknown;
}

/** `"replace" | "keep" | "alongside"` — install.py's three answers. */
export const REPLACE = 'replace';
export const KEEP = 'keep';
export const ALONGSIDE = 'alongside';
/** the bulk resolution key — install.py's `ALL = "*"` */
export const ALL_KEY = '*';
