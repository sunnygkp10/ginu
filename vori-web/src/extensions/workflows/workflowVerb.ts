/**
 * The canvas's one write door (`workflowedit`, task 70) — `workflow_verb`,
 * the generic act `vori/session.py` wires straight through to `on_ext` as
 * `workflow-<action>`, the SAME dispatch a spoken `ext workflow …` call
 * uses. A screen edit and a voice edit are validated identically because
 * they are, literally, the same function call.
 *
 * `callWorkflowVerb` wraps the ack-callback shape of `connection.act` in a
 * promise, since every caller here wants "did it work, and what came back"
 * rather than a fire-and-forget. Nothing here retries or queues — a failed
 * save just returns its refusal message for the caller to show via
 * `ValidationRefusal`; the next successful write on the same field tries
 * again from scratch.
 */
import type { ActParams } from 'vori-types';
import { connection } from '../../connection/connection';

export interface WorkflowVerbResult {
  ok: boolean;
  message: string;
  data?: Record<string, unknown>;
}

type WorkflowVerbParams = Omit<ActParams['workflow_verb'], 'action'>;

export function callWorkflowVerb(
  action: string, params: WorkflowVerbParams = {},
): Promise<WorkflowVerbResult> {
  return new Promise((resolve) => {
    connection.act('workflow_verb', { action, ...params }, (ok, why, data) => {
      resolve({ ok, message: ok ? '' : why, data: data as Record<string, unknown> | undefined });
    });
  });
}

/** `slug`'s step `stepId` gets `patch` merged onto it — a partial update,
 *  never a whole-step replace, matching `WorkflowVerbs.step_edit`. */
export function stepEdit(slug: string, stepId: string,
                         patch: Record<string, unknown>): Promise<WorkflowVerbResult> {
  return callWorkflowVerb('step-edit', { slug, step_id: stepId, patch });
}

export function stepAdd(slug: string, step: Record<string, unknown>,
                        after: string | null): Promise<WorkflowVerbResult> {
  return callWorkflowVerb('step-add', { slug, step, after: after ?? undefined });
}

export function stepDelete(slug: string, stepId: string): Promise<WorkflowVerbResult> {
  return callWorkflowVerb('step-delete', { slug, step_id: stepId });
}

/** The workflow's own fields — `name`/`use_when`/`description`/`enabled`/
 *  `settings`, whatever the caller includes in `patch`. */
export function workflowEdit(slug: string,
                             patch: Record<string, unknown>): Promise<WorkflowVerbResult> {
  return callWorkflowVerb('edit', { slug, patch });
}

export function workflowEnable(slug: string, enabled: boolean): Promise<WorkflowVerbResult> {
  return callWorkflowVerb(enabled ? 'enable' : 'disable', { slug });
}

export function namedListSet(slug: string, field: 'input' | 'output' | 'var',
                             spec: Record<string, unknown>): Promise<WorkflowVerbResult> {
  return callWorkflowVerb(`${field}-add`, { slug, spec });
}

export function namedListRemove(slug: string, field: 'input' | 'output' | 'var',
                                name: string): Promise<WorkflowVerbResult> {
  return callWorkflowVerb(`${field}-remove`, { slug, name });
}

/** The Run button's act. `by: "screen"` is what the run history prints as
 *  "started by …"; `inputs` carries the values the inputs dialog collected. */
export function runWorkflow(slug: string,
                            inputs?: Record<string, unknown>): Promise<WorkflowVerbResult> {
  return callWorkflowVerb('run', { slug, by: 'screen', ...(inputs ? { inputs } : {}) });
}

/** Hold a live run: after the step in flight, or `now` — the step's task is
 *  cancelled, its branch kept, and the step runs again on resume. */
export function pauseRun(runId: string, now = false): Promise<WorkflowVerbResult> {
  return callWorkflowVerb('pause', { run_id: runId, ...(now ? { now: true } : {}) });
}

export function resumeRun(runId: string): Promise<WorkflowVerbResult> {
  return callWorkflowVerb('resume', { run_id: runId });
}

export function stopRun(runId: string): Promise<WorkflowVerbResult> {
  return callWorkflowVerb('cancel', { run_id: runId, reason: 'stopped from the screen' });
}
