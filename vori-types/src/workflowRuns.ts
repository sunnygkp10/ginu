/**
 * The workflow run read model (`vori/extensions/workflow_runview.py`) —
 * what `ext.workflow_runs` and `ext.workflow_run` answer. Triggers and
 * hooks keep `ext.runs`/`ext.run`; nothing here applies to them.
 *
 * **Every time in these shapes is epoch SECONDS, as a number.** Convert
 * through `stampMs` (`vori-web/src/app/format.ts`) only — never multiply
 * by hand, never read one as milliseconds.
 */

/** A run's status. The live four plus `paused`, the four terminals, and
 *  `no-record`: neither a state file nor an end row survives, shown as
 *  "Ended, no record". */
export type WorkflowRunStatus =
  | 'running'
  | 'waiting'
  | 'checkpoint'
  | 'queued'
  | 'paused'
  | 'done'
  | 'failed'
  | 'cancelled'
  | 'needs-human'
  | 'no-record'
  | (string & {});

/** One small tag beside a verdict — `branch`, `sha`, `pass`, `ok`, `done`. */
export interface WorkflowVerdictTag {
  key: string;
  value: string;
}

/** One row of `ext.workflow_runs` — and the head of `ext.workflow_run`. */
export interface WorkflowRunSummary {
  run_id: string;
  status: WorkflowRunStatus;
  by: string;
  /** epoch seconds */
  started_at: number | null;
  /** epoch seconds; null while the run is live */
  finished_at: number | null;
  /** to now while live; null when there is nothing to measure */
  duration_s: number | null;
  steps_done: number;
  steps_total: number;
  /** what is in flight: one entry, or one per parallel branch */
  current: Array<{ step: string; title: string }>;
  /** why it ended, or what it is waiting on; '' when there is nothing to say */
  reason: string;
  /** how many times an ended run was reopened — still one row (D1) */
  reopened: number;
  /** false for a run that ended inside a minute without finishing a step;
   *  the list folds consecutive ones into one quiet line (D2) */
  got_going: boolean;
  /** `after_step` while a pause waits for the step in flight to finish
   *  ("Pausing after this step"); '' otherwise */
  pause: string;
}

/** The state a step attempt was left in. */
export type WorkflowStepState =
  | 'running'
  | 'waiting'
  | 'ok'
  | 'failed'
  | 'needs-human'
  | 'interrupted'
  | 'cancelled'
  | 'ended'
  | (string & {});

/** One attempt of one step. Duration is step_started to its closing event. */
export interface WorkflowTimelineStep {
  type: 'step';
  step: string;
  title: string;
  kind: string;
  agent: string;
  phase: string;
  /** the first step id of the parallel branch this ran in, or '' */
  branch: string;
  attempt: number;
  /** epoch seconds; null for a step seen only failing (its task gone) */
  started_at: number | null;
  ended_at: number | null;
  duration_s: number | null;
  state: WorkflowStepState;
  /** the one-line verdict (D5) */
  verdict: string;
  tags: WorkflowVerdictTag[];
  error: string;
  /** what the runner did after a failure: retry, stop, continue, step … */
  next_action: string;
  /** the task label a worker step spawned, or '' */
  task: string;
}

/** A run-level moment: started, paused, reopened, a note, the end … */
export interface WorkflowTimelineEvent {
  type: 'event';
  event: string;
  /** epoch seconds */
  started_at: number | null;
  ended_at: number | null;
  /** the moment in words */
  text: string;
  step: string;
  branch: string;
  /** fan events only: `fan_started` branches/join, `fan_joined`
   *  passed/failed, `branch_finished` status/error, lock events' lock */
  branches?: string[];
  join?: string;
  passed?: string[];
  failed?: string[];
  status?: string;
  error?: string;
  lock?: string;
}

/** One parallel branch inside a fan block: its own step and event rows. */
export interface WorkflowFanLane {
  /** the branch's first step id — what `branch` on its rows says */
  branch: string;
  state: 'running' | 'waiting-lock' | 'done' | 'failed' | 'needs-human'
    | 'cancelled' | 'interrupted' | (string & {});
  error: string;
  rows: Array<WorkflowTimelineStep | WorkflowTimelineEvent>;
}

/** A parallel stretch, folded: the fan-out step's branches side by side,
 *  then (in the main list) the `fan_joined` row and the join step's row. */
export interface WorkflowTimelineFan {
  type: 'fan';
  /** the fan-out step's id */
  step: string;
  /** the step every branch arrives at */
  join: string;
  /** epoch seconds */
  started_at: number | null;
  ended_at: number | null;
  duration_s: number | null;
  /** `joined` when every branch passed; `failed` when one did not */
  state: 'running' | 'joined' | 'failed' | 'ended' | (string & {});
  passed: string[];
  failed: string[];
  lanes: WorkflowFanLane[];
}

export type WorkflowTimelineRow =
  | WorkflowTimelineStep
  | WorkflowTimelineEvent
  | WorkflowTimelineFan;

/** `ext.workflow_runs {slug, limit?, before?}` */
export interface WorkflowRunsResult {
  runs: WorkflowRunSummary[];
}

/** `ext.workflow_run {slug, run_id}` */
export interface WorkflowRunDetail extends WorkflowRunSummary {
  slug: string;
  timeline: WorkflowTimelineRow[];
  /** the definition the run ran: its snapshot, or today's when pruned */
  definition: Record<string, unknown>;
  /** true when `definition` is not known to be what the run ran */
  older_version: boolean;
}
