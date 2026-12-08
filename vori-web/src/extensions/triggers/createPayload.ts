/**
 * What the New-trigger form sends (workflow redesign plan §4.5, task X4):
 * one builder per "when" and per "do", producing the `fields` of a
 * `trigger_verb` create. Pure — the form owns the controls, this owns the
 * shape the server's validator (`triggers._validate_area_fields`) accepts.
 *
 * `createPayloads.json` is the shared fixture: `scripts/
 * test_trigger_create_payloads.py` feeds every entry to the real validator,
 * and `createPayload.test.ts` proves this builder produces exactly those
 * entries. So "every payload the form can send passes the server" is one
 * fact checked from both ends, and the old blank stub is in the fixture as
 * the known-bad case.
 *
 * A trigger made here is created **off** unless the person ticked "Turn on
 * now": any payload that validates would otherwise be a live trigger that
 * files real tasks on a timer while the modal is still open.
 */

export type IntervalUnit = 'minutes' | 'hours' | 'days';

export type When =
  | { kind: 'every'; amount: number; unit: IntervalUnit }
  | { kind: 'at'; /** ISO-8601 with its UTC offset */ at: string }
  | { kind: 'task_finished' }
  | { kind: 'startup' }
  | { kind: 'file_change'; target: string; pollAmount?: number; pollUnit?: IntervalUnit };

export type Do =
  | { kind: 'workflow'; workflow: string }
  | { kind: 'task'; agent: string; brief: string; project: string }
  | { kind: 'attention'; action: string };

export interface TriggerForm {
  name: string;
  when: When;
  do: Do;
  turnOnNow?: boolean;
  useWhen?: string;
}

export interface TriggerFields {
  name: string;
  use_when?: string;
  enabled: boolean;
  trigger_source: Record<string, unknown>;
  condition: null;
  action: Record<string, unknown>;
}

export const SECONDS_PER: Record<IntervalUnit, number> = {
  minutes: 60, hours: 3600, days: 86400,
};

/** The server's bounds (`triggers._SCHEDULE_INTERVAL_RANGE`, `_POLL_S_RANGE`). */
export const INTERVAL_RANGE_S = [1, 7 * 86400] as const;
export const POLL_RANGE_S = [5, 86400] as const;
export const DEFAULT_POLL_S = 300;

export function toSeconds(amount: number, unit: IntervalUnit): number {
  return Math.round(amount * SECONDS_PER[unit]);
}

function pad(n: number): string {
  return String(n).padStart(2, '0');
}

/** `2026-11-16T09:00` (a date-time control's value) plus an offset in
 *  minutes east of UTC becomes `2026-11-16T09:00:00+01:00`. The server
 *  refuses a time with no offset rather than guess one. */
export function isoWithOffset(local: string, offsetMinutes: number): string {
  const base = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$/.test(local)
    ? (local.length === 16 ? `${local}:00` : local) : '';
  if (!base) return '';
  const sign = offsetMinutes < 0 ? '-' : '+';
  const abs = Math.abs(Math.round(offsetMinutes));
  return `${base}${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
}

/** This machine's offset for a given moment, east of UTC positive. */
export function localOffsetMinutes(at: Date = new Date()): number {
  return -at.getTimezoneOffset();
}

export function triggerSource(when: When): Record<string, unknown> {
  switch (when.kind) {
    case 'every':
      return { kind: 'schedule', interval_s: toSeconds(when.amount, when.unit) };
    case 'at':
      return { kind: 'at', at: when.at.trim() };
    case 'task_finished':
      return { kind: 'task_finished' };
    case 'startup':
      return { kind: 'startup' };
    case 'file_change': {
      const source: Record<string, unknown> = { kind: 'file_change', target: when.target.trim() };
      if (when.pollAmount !== undefined) {
        source.poll_s = toSeconds(when.pollAmount, when.pollUnit ?? 'minutes');
      }
      return source;
    }
  }
}

export function triggerAction(action: Do): Record<string, unknown> {
  switch (action.kind) {
    case 'workflow':
      return { kind: 'workflow', workflow: action.workflow.trim() };
    case 'task':
      return {
        kind: 'task', agent: action.agent.trim(), brief: action.brief.trim(),
        project: action.project.trim(),
      };
    case 'attention':
      return { kind: 'attention', action: action.action.trim() };
  }
}

/** Mistakes the form can see before sending, in the server's own words
 *  where it has them. The server stays the authority; this only saves a
 *  round trip for the obvious ones. */
export function formProblems(form: TriggerForm): string[] {
  const problems: string[] = [];
  if (!form.name.trim()) problems.push('name: required');
  const { when } = form;
  if (when.kind === 'every') {
    const s = toSeconds(when.amount, when.unit);
    if (!Number.isFinite(s) || s < INTERVAL_RANGE_S[0] || s > INTERVAL_RANGE_S[1]) {
      problems.push('interval: must be between 1 second and 7 days');
    }
  } else if (when.kind === 'at') {
    if (!when.at.trim()) problems.push('at: pick a date and time');
  } else if (when.kind === 'file_change') {
    if (!when.target.trim()) problems.push('target: a repo path or a glob');
    if (when.pollAmount !== undefined) {
      const s = toSeconds(when.pollAmount, when.pollUnit ?? 'minutes');
      if (!Number.isFinite(s) || s < POLL_RANGE_S[0] || s > POLL_RANGE_S[1]) {
        problems.push('poll: must be between 5 seconds and 1 day');
      }
    }
  }
  const act = form.do;
  if (act.kind === 'workflow' && !act.workflow.trim()) problems.push('workflow: pick one');
  if (act.kind === 'task') {
    if (!act.agent.trim()) problems.push('agent: pick one');
    if (!act.brief.trim()) problems.push('brief: what the filed task is asked to do');
    if (!act.project.trim()) problems.push('project: which repo the task runs in');
  }
  if (act.kind === 'attention' && !act.action.trim()) {
    problems.push('action: what you must do, starting with a verb');
  }
  return problems;
}

/** The `fields` for `triggerCreate`. Created off unless `turnOnNow`. */
export function buildTriggerFields(form: TriggerForm): TriggerFields {
  const fields: TriggerFields = {
    name: form.name.trim(),
    enabled: form.turnOnNow === true,
    trigger_source: triggerSource(form.when),
    condition: null,
    action: triggerAction(form.do),
  };
  const useWhen = form.useWhen?.trim();
  if (useWhen) fields.use_when = useWhen;
  return fields;
}
