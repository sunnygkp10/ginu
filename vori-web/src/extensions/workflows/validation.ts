/**
 * Groups `ext.workflow_report`'s flat message lists by the step they name,
 * so the canvas can show a refusal on the offending node rather than one
 * undifferentiated wall of text (`workflowedit`, task 70).
 *
 * `workflow_validate.py` writes every message by hand, in prose, and does
 * not carry a structured `step_id` field alongside it — the messages
 * themselves are the interface (`report_for` is what the CLI reads aloud
 * too). Every message that names a step does it by backtick-quoting that
 * step's id somewhere in the sentence (`` step `triage`: ... ``, `` `triage`
 * sends to `missing`, which doesn't exist ``), so the grouping rule is:
 * take the first backtick-quoted token that is actually one of this
 * workflow's step ids. A message with no such token — "this workflow has
 * steps but no `start`", an input's own name — is a definition-level
 * problem, shown once at the top of the inspector instead.
 */
export interface WorkflowReport {
  problems: string[];
  warnings: string[];
}

export interface GroupedProblems {
  /** step id → every message that names it, problems before warnings */
  byStep: Map<string, string[]>;
  /** everything that names no step in this workflow */
  general: string[];
}

const BACKTICKED = /`([^`]+)`/g;

function stepIdIn(message: string, knownIds: ReadonlySet<string>): string | null {
  for (const m of message.matchAll(BACKTICKED)) {
    if (knownIds.has(m[1])) return m[1];
  }
  return null;
}

export function groupProblems(report: WorkflowReport | undefined | null,
                              knownIds: ReadonlySet<string>): GroupedProblems {
  const byStep = new Map<string, string[]>();
  const general: string[] = [];
  for (const message of [...(report?.problems ?? []), ...(report?.warnings ?? [])]) {
    const stepId = stepIdIn(message, knownIds);
    if (stepId) {
      const list = byStep.get(stepId) ?? [];
      list.push(message);
      byStep.set(stepId, list);
    } else {
      general.push(message);
    }
  }
  return { byStep, general };
}
