/**
 * The three one-line facts at the top of the side panel when nothing is
 * selected (plan §4.4): how the workflow starts, what happens when it is
 * already running, and what happens on an error. Pure, from the definition.
 */
import { sourceSummary, type TriggerSource } from '../triggers/format';
import type { WorkflowDefinition } from './graph';

export interface WorkflowFacts { starts: string; ifBusy: string; onError: string }

const BUSY: Record<string, string> = {
  skip: 'a second run is refused',
  queue: 'a second run waits its turn',
  cancel_running: 'a second run replaces the first',
};

const ERROR_ROUTE: Record<string, string> = {
  'notify-and-stop': 'tells you and stops',
  stop: 'stops the run',
  continue: 'carries on',
  notify: 'tells you',
};

export function workflowFacts(def: WorkflowDefinition | null | undefined): WorkflowFacts {
  const settings = (def?.settings ?? {}) as {
    concurrency?: { on_busy?: string }; on_error?: { route?: string };
  };
  const trigger = def?.trigger as TriggerSource | null | undefined;
  const starts = trigger && trigger.kind
    ? `${sourceSummary(trigger)} or the Run button`
    : 'by voice or the Run button · no trigger';
  const busy = settings.concurrency?.on_busy ?? 'skip';
  const route = settings.on_error?.route ?? 'notify-and-stop';
  return {
    starts,
    ifBusy: BUSY[busy] ?? busy,
    onError: ERROR_ROUTE[route] ?? route,
  };
}
