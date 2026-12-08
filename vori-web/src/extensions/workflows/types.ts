/**
 * The Workflows list's own row shapes — `workflowlist`, task 68.
 *
 * `WorkflowExtensionRow` is `vori/extensions/workflows.py`'s `_facade_row`:
 * the twelve `ExtensionRow` keys plus `description`, `trigger` and
 * `step_count`. `trigger` is declared with the same shape a Triggers
 * definition's own `trigger_source` uses (design §3.5.4: "Triggers owns
 * the record and the tick", so a workflow's declaration is the same map
 * that becomes an actual trigger, `origin: workflow:<slug>`) — reused from
 * `../triggers/format` rather than redeclared.
 *
 * `WorkflowRunActivity` is `ext_activity.runs[i]`
 * (`workflow_runner.py:activity_rows`) — live and suspended runs only,
 * never history. `ExtActivitySlice.runs` is untyped
 * (`Array<Record<string, unknown>>`) on purpose (design §2.9 predates
 * Workflows landing), so this is this screen's own cast, the same way
 * `TriggerActivity` casts `ext_activity.triggers`.
 */
import type { ExtensionRow } from 'vori-types';
import type { TriggerSource } from '../triggers/format';

export interface WorkflowExtensionRow extends ExtensionRow {
  description: string;
  /** the workflow's declared entry point, or `null` — "started by voice" */
  trigger: TriggerSource | null;
  step_count: number;
}

/** A run's status (`workflow_runner.py`'s `RUNNING`/`WAITING`/`CHECKPOINT`/
 *  `QUEUED`/`DONE`/`FAILED`/`CANCELLED`). Only the first four ever appear here —
 *  `activity_rows()` reads `live_runs()`, which is live-and-suspended only. */
export type WorkflowRunStatus = 'running' | 'waiting' | 'checkpoint' | 'queued' | (string & {});

export interface WorkflowRunActivity {
  run_id: string;
  workflow: string; // the slug
  name: string;
  status: WorkflowRunStatus;
  by: string;
  step: string;
  step_index: number;
  step_count: number;
  started_at: number;
  updated_at: number;
  message: string;
  error: string;
  armed: string[];
  /** `after_step` while a pause waits for the step in flight; '' otherwise */
  pause?: string;
  older_version: boolean;
  /** Each finished step's outcome, oldest first. Absent on an older backend. */
  history?: { step: string; status: string }[];
  /** step id -> the task that step spawned, kept after it finishes. */
  task_labels?: Record<string, string>;
  /** Every cursor in flight — one per live parallel branch. Absent on an
   *  older backend; `step` above is the first of these. */
  steps?: { step: string; branch: string }[];
  /** Each fan-out's branch statuses by branch (first step id). */
  fans?: Record<string, { join: string; joined: boolean; branches: Record<string, string> }>;
}

/** The other five areas' own rows, handed down to the inspector/editors
 *  (`workflowedit`, task 70) for their pickers — an `agent` step's
 *  `SlugPicker`, a `call` step's integration list, and so on. One shape,
 *  reused by every component in this file that needs a picker rather than
 *  redeclaring the same six-key record in each. */
export interface WorkflowAreaRows {
  agents: ExtensionRow[];
  skills: ExtensionRow[];
  integrations: ExtensionRow[];
  surfaces: ExtensionRow[];
  workflows: ExtensionRow[];
  triggers: ExtensionRow[];
}
