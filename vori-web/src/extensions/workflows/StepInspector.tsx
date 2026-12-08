import { TextField } from '../../components/Field';
import { Presence } from '../../components/Presence';
/**
 * The step inspector (`workflowcanvas` task 69, made editable by
 * `workflowedit` task 70) — a raised panel beside the canvas, showing and
 * now editing whatever is selected. Every field commits on its own, on
 * blur or on choice, as an ordinary act (`workflowVerb.stepEdit` →
 * `WorkflowVerbs.step_edit`, the exact verb a spoken `ext workflow step
 * edit` call makes) — there is no separate "save" button anywhere in this
 * file, because a field that has not been touched has nothing to save and
 * a field that has already committed.
 *
 * Four bands, same order the read-only version shipped with: what it is,
 * its own parameters (now `StepKindFields`' editable switch), the
 * retry/timeout/on-error row, and its `set`/`append` rows. With nothing
 * selected it shows the definition's own facts — inputs, outputs, vars,
 * settings — plus the one place a new step gets born: "add a step."
 *
 * Inline validation (`groupProblems`, task 70's own) renders at the top of
 * whichever view is showing the offending step, through the shared
 * `ValidationRefusal` — the same component every other area's save/enable
 * refusal uses, never a second error pattern for Workflows alone.
 */
import { ArrowLeft, ChevronLeft, ChevronRight, Plus, Trash2 } from 'lucide-react';
import { Fragment, useState } from 'react';
import type { ReactNode } from 'react';
import { Button } from '../../components/Button';
import { Card } from '../../components/Card';
import { IconButton } from '../../components/IconButton';
import { Sheet } from '../../components/Sheet';
import { Divider } from '../../components/Divider';
import { ChipField } from '../shared/ChipField';
import { ValidationRefusal } from '../shared/ValidationRefusal';
import { toYamlish } from '../triggers/format';
import { Disclosure } from './Disclosure';
import { Link } from 'react-router-dom';
import { StatusDot } from '../../components/StatusDot';
import type { WorkflowRunDetail, WorkflowTimelineStep } from 'vori-types';
import { describeStep, outline } from './describe';
import { taskHref } from './format';
import { attemptColor, attemptWord, lastAttempt } from './lastRun';
import { durationText, startedText } from './runModel';
import { workflowFacts } from './workflowFacts';
import { ExpressionField } from './ReferencePicker';
import { STEP_KINDS, type NewStepKind } from './stepKinds';
import { StepKindFields } from './StepKindFields';
import {
  EditableNumber, EditableSelect, EditableText, FieldRow, KeyValueEditor, StepPicker,
  entriesToMap, mapToEntries,
} from './fields';
import { stepAdd, stepDelete, stepEdit, namedListRemove, namedListSet } from './workflowVerb';
import {
  errorRoute, pickerLabel, siblingSteps, stepLabel,
  type WorkflowDefinition, type WorkflowInput, type WorkflowStep,
} from './graph';
import type { WorkflowAreaRows } from './types';
import { ICON } from '../../components/icons'

/** Past this many characters a brief is shown cut, with "show all". */
const BRIEF_CHARS = 160;

function Band({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-xs">
      <h3 className="font-mono text-label uppercase text-fg-faint">{title}</h3>
      {children}
    </section>
  );
}

function Row({ name, value }: { name: string; value: unknown }) {
  const complex = value !== null && typeof value === 'object';
  return (
    <div className="flex flex-col gap-3xs">
      <span className="font-mono text-label text-fg-faint">{name}</span>
      {complex ? (
        <pre className="overflow-x-auto whitespace-pre-wrap break-words font-mono text-label text-fg-muted">
          {toYamlish(value)}
        </pre>
      ) : (
        <span className="break-words text-body text-fg">
          {value === undefined || value === '' ? '—' : String(value)}
        </span>
      )}
    </div>
  );
}

/** The reliability row, editable — retry, timeout, on-error, all optional
 *  and all cleared by committing an empty value (never a hidden default:
 *  a person reading this panel is editing what the FILE says). `on_error`'s
 *  target only makes sense once `step` is the chosen route. */
function ReliabilityFields({ step, def, commit }: {
  step: WorkflowStep; def: WorkflowDefinition; commit: (patch: Record<string, unknown>) => void;
}) {
  const { route, target } = errorRoute(step);
  const siblings = siblingSteps(def, step.id);
  return (
    <Band title="if it goes wrong">
      <div className="grid grid-cols-2 gap-sm">
        <FieldRow label="retries">
          <EditableNumber
            value={step.retry?.attempts} min={0} placeholder="0"
            onCommit={(v) => commit({ retry: { ...step.retry, attempts: v ?? null } })}
          />
        </FieldRow>
        <FieldRow label="backoff (s)">
          <EditableNumber
            value={step.retry?.backoff_s} min={0} placeholder="0"
            onCommit={(v) => commit({ retry: { ...step.retry, backoff_s: v ?? null } })}
          />
        </FieldRow>
      </div>
      <FieldRow label="timeout (s)">
        <EditableNumber
          value={typeof step.timeout_s === 'number' ? step.timeout_s : undefined}
          min={1} placeholder="no timeout"
          onCommit={(v) => commit({ timeout_s: v ?? null })}
        />
      </FieldRow>
      <FieldRow label="on error">
        <EditableSelect
          value={(route || undefined) as 'workflow' | 'stop' | 'continue' | 'step' | undefined}
          options={[
            { value: 'workflow', label: "explicitly: the workflow's own route" },
            { value: 'stop', label: 'stop this run' },
            { value: 'continue', label: 'continue past it' },
            { value: 'step', label: 'hand to a step' },
          ]}
          allowEmpty emptyLabel="not set — the workflow's own route"
          onCommit={(v) => commit({ on_error: v ?? null })}
        />
      </FieldRow>
      {route === 'step' && (
        <FieldRow label="hand off to">
          <StepPicker
            value={target} steps={siblings}
            onCommit={(v) => commit({ on_error: { route: 'step', step: v ?? null } })}
          />
        </FieldRow>
      )}
    </Band>
  );
}

function SetAppendFields({ step, def, commit }: {
  step: WorkflowStep; def: WorkflowDefinition; commit: (patch: Record<string, unknown>) => void;
}) {
  const renderValue = (v: string, onCommit: (next: string) => void) => (
    <ExpressionField value={v} stepId={step.id} def={def} onCommit={onCommit} />
  );
  return (
    <Band title="after it succeeds">
      <KeyValueEditor
        label="set" entries={mapToEntries(step.set)} namePlaceholder="var name" addLabel="set a var"
        onChange={(next) => commit({ set: entriesToMap(next) })}
        renderValue={renderValue}
      />
      <KeyValueEditor
        label="append" entries={mapToEntries(step.append)} namePlaceholder="var name" addLabel="append to a var"
        onChange={(next) => commit({ append: entriesToMap(next) })}
        renderValue={renderValue}
      />
    </Band>
  );
}

/** Every kind but `branch`/`checkpoint`/`stop` carries a plain `next` —
 *  those three own their outgoing edges another way (cases+else, options,
 *  nothing at all), and `StepKindFields` already renders the first two. */
function NextField({ step, def, commit }: {
  step: WorkflowStep; def: WorkflowDefinition; commit: (patch: Record<string, unknown>) => void;
}) {
  if (step.kind === 'branch' || step.kind === 'checkpoint' || step.kind === 'stop') return null;
  const siblings = siblingSteps(def, step.id);
  if (Array.isArray(step.next)) {
    return (
      <FieldRow label="goes to, in parallel">
        <span className="font-mono text-label text-fg">{step.next.join(', ')}</span>
      </FieldRow>
    );
  }
  return (
    <FieldRow label="goes to">
      <StepPicker
        value={typeof step.next === 'string' ? step.next : undefined} steps={siblings}
        emptyLabel="— nothing next —"
        onCommit={(v) => commit({ next: v ?? null })}
      />
    </FieldRow>
  );
}

function StepView({ step, def, slug, problems, rows, lastRun, onDeleted, onSelect, onBack }: {
  step: WorkflowStep; def: WorkflowDefinition; slug: string; problems: string[];
  rows: WorkflowAreaRows;
  /** this step's most recent attempt in the run the page knows about */
  lastRun: WorkflowTimelineStep | null;
  onDeleted: () => void;
  onSelect: (id: string) => void;
  /** back to the workflow overview */
  onBack: () => void;
}) {
  const [error, setError] = useState('');
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  // Bumped on every refusal, and used below as a `key` — a refused commit
  // leaves the vault (and `step`) unchanged, so the field that just wrote
  // a rejected value has no prop change to notice; remounting is what
  // makes it re-read `step` and show what's actually saved (B6).
  const [refuseSeq, setRefuseSeq] = useState(0);

  const commit = (patch: Record<string, unknown>) => {
    setError('');
    stepEdit(slug, step.id, patch).then((r) => {
      if (!r.ok) { setError(r.message); setRefuseSeq((n) => n + 1); }
    });
  };

  const bodyCount = Array.isArray(step.body) ? step.body.length : 0;
  const d = describeStep(step, def);
  // Step order is the list order — the same numbers the overview's outline
  // shows. A step drawn inside a loop frame is not in that list, so it has
  // no neighbours and both arrows rest.
  const order = outline(def).flatMap((section) => section.rows.map((r) => r.id));
  const at = order.indexOf(step.id);
  const prevId = at > 0 ? order[at - 1] : undefined;
  const nextId = at >= 0 && at < order.length - 1 ? order[at + 1] : undefined;
  const [showAll, setShowAll] = useState(false);
  const longBrief = d.brief.length > BRIEF_CHARS;

  return (
    <Fragment key={refuseSeq}>
      <nav aria-label="step navigation" className="flex items-center gap-xs">
        <Button variant="ghost" size="compact" onClick={onBack}>
          <span className="flex items-center gap-2xs whitespace-nowrap"><ArrowLeft size={ICON.inline} strokeWidth={1.5} /> Overview</span>
        </Button>
        <span className="flex-1" />
        <IconButton size="compact" variant="ghost" label="Previous step" disabled={!prevId}
                    onClick={() => prevId && onSelect(prevId)}>
          <ChevronLeft size={ICON.inline} strokeWidth={1.5} />
        </IconButton>
        <IconButton size="compact" variant="ghost" label="Next step" disabled={!nextId}
                    onClick={() => nextId && onSelect(nextId)}>
          <ChevronRight size={ICON.inline} strokeWidth={1.5} />
        </IconButton>
      </nav>
      <header className="flex flex-col gap-3xs">
        <span className="text-body text-fg-faint">
          Step {d.index} of {d.total}{d.phase ? ` · ${d.phase}` : ''}
        </span>
        <div className="flex items-baseline gap-sm">
          <h2 className="min-w-0 flex-1 break-words text-subhead font-semibold text-fg">{d.title}</h2>
          <span className="shrink-0 font-mono text-body text-fg-faint">{d.kindLine}</span>
        </div>
      </header>

      <Presence>{(problems.length > 0 || error) && (
        <div className="flex flex-col gap-xs">
          {error && <ValidationRefusal message={error} />}
          {problems.map((p, i) => <ValidationRefusal key={i} message={p} />)}
        </div>
      )}</Presence>

      <Band title="What it does">
        <p className="text-body text-fg">{d.what}</p>
        {d.brief && (
          <blockquote className="whitespace-pre-wrap break-words text-body text-fg-muted">
            {showAll || !longBrief ? d.brief : `${d.brief.slice(0, BRIEF_CHARS).trimEnd()}…`}
          </blockquote>
        )}
        {longBrief && (
          <button type="button" className="self-start text-body text-accent-text hover:underline"
                  onClick={() => setShowAll((v) => !v)}>
            {showAll ? 'show less' : 'show all'}
          </button>
        )}
        {d.answer && <p className="text-body text-fg-muted">{d.answer}</p>}
        {d.notes.map((n) => <p key={n} className="text-body text-fg" data-parallel-note>{n}</p>)}
        {bodyCount > 0 && (
          <p className="text-body text-fg-muted">
            Its {bodyCount} inner step{bodyCount === 1 ? '' : 's'} are drawn inside the frame on the
            canvas. Select one there to read or edit it.
          </p>
        )}
      </Band>

      {d.then.length > 0 && (
        <Band title="Then">
          <ul className="flex flex-col gap-3xs">
            {d.then.map((e, i) => (
              <li key={`${e.kind}:${e.to}:${i}`} className="text-body text-fg">
                <button type="button" onClick={() => onSelect(e.to)}
                        className="text-left hover:underline">
                  {e.label !== 'Then' && <span className="text-fg-muted">{e.label} </span>}→ {e.target}
                </button>
              </li>
            ))}
          </ul>
        </Band>
      )}

      <Band title="If it fails">
        <p className="text-body text-fg">{d.ifItFails}</p>
      </Band>

      {lastRun && (
        <Band title="Last run">
          <div className="flex flex-wrap items-center gap-x-sm gap-y-3xs text-body">
            <span className="flex items-center gap-xs font-medium" style={{ color: attemptColor(lastRun.state) }}>
              <StatusDot /> {attemptWord(lastRun.state)}
            </span>
            {durationText(lastRun.duration_s) && <span className="text-fg-muted">{durationText(lastRun.duration_s)}</span>}
            {startedText(lastRun.started_at) && <span className="text-fg-muted">{startedText(lastRun.started_at)}</span>}
            {lastRun.task && (
              <Link to={taskHref(lastRun.task)} className="text-accent-text hover:underline">open task</Link>
            )}
          </div>
          {(lastRun.error || lastRun.verdict) && (
            <p className="break-words text-body" style={{ color: lastRun.error ? 'var(--error)' : 'var(--fg-muted)' }}>
              {lastRun.error || lastRun.verdict}
            </p>
          )}
        </Band>
      )}

      <Divider placement="row" className="mx-0" />

      <Disclosure title="Edit this step" key={`${step.id}:${refuseSeq}`} defaultOpen={Boolean(error)}>
        <div className="flex items-center gap-xs">
          <span className="font-mono text-label text-fg-faint">id: {step.id}</span>
          <span className="flex-1" />
          {confirmingDelete ? (
            <span className="flex items-center gap-xs">
              <span className="font-mono text-label text-fg-faint">delete this step?</span>
              <Button variant="danger" size="compact" onClick={() => stepDelete(slug, step.id).then((r) => {
                if (!r.ok) { setError(r.message); setConfirmingDelete(false); return; }
                onDeleted();
              })}>
                yes, delete
              </Button>
              <Button variant="ghost" size="compact" onClick={() => setConfirmingDelete(false)}>cancel</Button>
            </span>
          ) : (
            <Button variant="ghost" size="compact" onClick={() => setConfirmingDelete(true)}>
              <span className="flex items-center gap-2xs"><Trash2 size={ICON.micro} strokeWidth={1.5} /> delete</span>
            </Button>
          )}
        </div>
        <FieldRow label="title">
          <EditableText value={step.title ?? ''} placeholder={stepLabel(step)} onCommit={(v) => commit({ title: v || null })} />
        </FieldRow>


      <Band title="parameters">
        <div className="flex flex-col gap-md">
          <StepKindFields step={step} def={def} commit={commit} rows={rows} />
        </div>
      </Band>


      <NextField step={step} def={def} commit={commit} />

      <ReliabilityFields step={step} def={def} commit={commit} />

      <SetAppendFields step={step} def={def} commit={commit} />

      <Band title="arms, while this run is alive">
        <ChipField
          label="" values={step.arms ?? []} placeholder="+ arm a trigger"
          onChange={(next) => commit({ arms: next })}
        />
      </Band>
      </Disclosure>
    </Fragment>
  );
}

function NamedListEditor({ label, field, slug, items, def, showRequiredAsk }: {
  label: string; field: 'input' | 'output' | 'var'; slug: string;
  items: WorkflowInput[] | undefined; def: WorkflowDefinition; showRequiredAsk: boolean;
}) {
  const [newName, setNewName] = useState('');
  const [error, setError] = useState('');
  const rows = items ?? [];

  const patch = (name: string, fields: Record<string, unknown>) => {
    setError('');
    namedListSet(slug, field, { name, ...fields }).then((r) => { if (!r.ok) setError(r.message); });
  };
  const remove = (name: string) => {
    setError('');
    return namedListRemove(slug, field, name).then((r) => { if (!r.ok) setError(r.message); });
  };
  const add = () => {
    const name = newName.trim();
    if (!name) return;
    setError('');
    return namedListSet(slug, field, { name }).then((r) => {
      if (!r.ok) { setError(r.message); return; }
      setNewName('');
    });
  };

  return (
    <Band title={label}>
      <div className="flex flex-col gap-sm">
        {rows.length === 0 && <span className="text-body text-fg-faint">none yet</span>}
        {rows.map((item) => (
          <Sheet key={item.name} level="well" className="flex flex-col gap-xs p-sm">
            <div className="flex items-center gap-xs">
              <span className="font-mono text-body text-fg">{item.name}</span>
              <span className="flex-1" />
              <IconButton size="compact" variant="ghost" label={`remove ${item.name}`} tooltip={false}
                          onClick={() => remove(item.name ?? '')}>
                <Trash2 size={ICON.micro} strokeWidth={1.5} />
              </IconButton>
            </div>
            <FieldRow label="type">
              <EditableText value={item.type ?? ''} placeholder="free text — Ginu never validates this" onCommit={(v) => patch(item.name ?? '', { type: v || null })} />
            </FieldRow>
            <FieldRow label="description">
              <EditableText value={item.description ?? ''} placeholder="what it's for" onCommit={(v) => patch(item.name ?? '', { description: v || null })} />
            </FieldRow>
            <FieldRow label="default">
              <ExpressionField
                value={typeof item.default === 'string' ? item.default : item.default === undefined || item.default === null ? '' : JSON.stringify(item.default)}
                stepId={null} def={def} placeholder="none"
                onCommit={(v) => patch(item.name ?? '', { default: v || null })}
              />
            </FieldRow>
            {showRequiredAsk && (
              <>
                <FieldRow label="required">
                  <EditableSelect
                    value={item.required ? 'yes' : 'no'}
                    options={[{ value: 'yes', label: 'yes' }, { value: 'no', label: 'no' }]}
                    onCommit={(v) => patch(item.name ?? '', { required: v === 'yes' })}
                  />
                </FieldRow>
                <FieldRow label="ask, if nobody said it first">
                  <EditableText value={item.ask ?? ''} placeholder="how Ginu asks for it" onCommit={(v) => patch(item.name ?? '', { ask: v || null })} />
                </FieldRow>
              </>
            )}
          </Sheet>
        ))}
        <div className="flex items-center gap-xs">
          <TextField
            value={newName} onChange={(e) => setNewName(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') add(); }}
            placeholder={`new ${field} name`}
            className="w-full"
          />
          <IconButton size="compact" variant="secondary" label={`add a ${field}`} tooltip={false} onClick={add}>
            <Plus size={ICON.inline} strokeWidth={1.5} />
          </IconButton>
        </div>
        {error && <ValidationRefusal message={error} />}
      </div>
    </Band>
  );
}

/** The one place a step is born by hand rather than by voice — a kind, an
 *  id, and whatever fields that kind cannot run without. **Every write
 *  checks required fields, on every save, whether the workflow is on or
 *  off** (`workflows._validate_steps`'s own docstring: "on every write —
 *  enabled or not") — unlike an EXISTING step's edit, which can leave a
 *  field blank because the step already exists to leave blank, a brand
 *  new `agent` step with no `agent` or `prompt` is refused outright by
 *  `step-add` itself. So this form collects them here, through the SAME
 *  `StepKindFields` an existing step edits with, except `commit` merges
 *  into a local draft instead of writing — one `step-add` call fires only
 *  once "add" is pressed, carrying the whole step at once. */
function AddStep({ slug, def, selectedId, rows, onAdded }: {
  slug: string; def: WorkflowDefinition; selectedId: string | null;
  rows: WorkflowAreaRows;
  onAdded: (id: string) => void;
}) {
  const [kind, setKind] = useState<NewStepKind>('agent');
  const [id, setId] = useState('');
  const [after, setAfter] = useState<string | undefined>(selectedId ?? undefined);
  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [error, setError] = useState('');
  const steps = (def.steps ?? []).map((s) => ({ id: s.id, title: pickerLabel(s) }));

  const changeKind = (next: NewStepKind) => { setKind(next); setDraft({}); };
  const draftStep = { id: id.trim() || '(new step)', kind, ...draft } as WorkflowStep;

  const add = () => {
    const trimmed = id.trim();
    if (!trimmed) { setError('a step needs an id'); return; }
    setError('');
    return stepAdd(slug, { id: trimmed, kind, ...draft }, after ?? null).then((r) => {
      if (!r.ok) { setError(r.message); return; }
      setId(''); setDraft({});
      onAdded(trimmed);
    });
  };

  return (
    <Band title="add a step">
      <div className="flex flex-col gap-xs">
        <FieldRow label="kind">
          <EditableSelect
            value={kind}
            options={STEP_KINDS.map((k) => ({ value: k, label: k }))}
            onCommit={(v) => v && changeKind(v)}
          />
        </FieldRow>
        <FieldRow label="id">
          <TextField
            value={id} onChange={(e) => setId(e.target.value)}
            placeholder="a short id — used in {{steps.…}} references"
            className="w-full"
          />
        </FieldRow>
        <FieldRow label="after">
          <StepPicker value={after} steps={steps} emptyLabel="— the workflow's own start —" onCommit={setAfter} />
        </FieldRow>
        <StepKindFields
          step={draftStep} def={def} commit={(patch) => setDraft((d) => ({ ...d, ...patch }))} rows={rows}
        />
        <Button variant="secondary" size="compact" onClick={add}>
          <span className="flex items-center gap-2xs"><Plus size={ICON.inline} strokeWidth={1.5} /> add</span>
        </Button>
        {error && <ValidationRefusal message={error} />}
      </div>
    </Band>
  );
}

/** What the workflow does, read first (plan §4.4, D11): a few sentences, the
 *  three start/busy/error facts, then the numbered outline by phase. Editing
 *  lives below it — Data and Settings collapsed, and "add a step". */
function DefinitionView({ def, slug, stepCount, problems, lastSelected, rows, onStepAdded, onSelect }: {
  def: WorkflowDefinition; slug: string; stepCount: number; problems: string[];
  lastSelected: string | null;
  rows: WorkflowAreaRows;
  onStepAdded: (id: string) => void;
  onSelect: (id: string) => void;
}) {
  const [adding, setAdding] = useState(false);
  const settings = Object.entries(def.settings ?? {}).filter(([, v]) =>
    v !== null && v !== undefined && v !== '' && !(typeof v === 'object' && Object.keys(v as object).length === 0));
  const facts = workflowFacts(def);
  const sections = outline(def);
  const dataCount = (def.inputs?.length ?? 0) + (def.outputs?.length ?? 0) + (def.vars?.length ?? 0);
  const about = (def.description || def.use_when || '').trim();
  return (
    <>
      <header className="flex flex-col gap-xs">
        <h2 className="text-subhead font-semibold text-fg">What this workflow does</h2>
        <p className="text-body text-fg-muted">{about || 'No description yet.'}</p>
      </header>

      <Presence>{problems.length > 0 && (
        <div className="flex flex-col gap-xs">
          {problems.map((p, i) => <ValidationRefusal key={i} message={p} />)}
        </div>
      )}</Presence>

      <dl className="grid grid-cols-[auto_1fr] gap-x-md gap-y-3xs text-body">
        <dt className="text-fg-faint">Starts</dt><dd className="text-fg">{facts.starts}</dd>
        <dt className="text-fg-faint">If busy</dt><dd className="text-fg">{facts.ifBusy}</dd>
        <dt className="text-fg-faint">On error</dt><dd className="text-fg">{facts.onError}</dd>
      </dl>

      <Divider placement="row" className="mx-0" />

      <section className="flex flex-col gap-sm" aria-label="steps">
        <h3 className="text-body font-medium text-fg">
          Steps <span className="text-body font-normal text-fg-faint">{stepCount}</span>
        </h3>
        {sections.length === 0 && (
          <span className="text-body text-fg-faint">No steps yet.</span>
        )}
        {sections.map((section, i) => (
          <div key={`${section.phase ?? ''}:${i}`} className="flex flex-col gap-3xs">
            {section.phase && (
              <span className="font-mono text-label uppercase text-fg-faint">{section.phase}</span>
            )}
            {section.rows.map((row) => (
              <button
                key={row.id} type="button" onClick={() => onSelect(row.id)}
                className="flex w-full items-baseline gap-sm rounded-sm px-xs py-3xs text-left transition-colors duration-micro hover:bg-hover"
              >
                <span className="w-6 shrink-0 text-right font-mono text-body text-fg-faint">{row.n}</span>
                <span className="flex min-w-0 flex-1 flex-col">
                  <span className="truncate text-body text-fg">{row.title}</span>
                  {row.summary && <span className="truncate text-body text-fg-faint">{row.summary}</span>}
                </span>
              </button>
            ))}
          </div>
        ))}
      </section>

      <Divider placement="row" className="mx-0" />

      <Disclosure
        title="Data (inputs, outputs, variables)" summary={dataCount === 0 ? 'none' : String(dataCount)}
        defaultOpen={dataCount > 0}
      >
        <NamedListEditor label="inputs" field="input" slug={slug} items={def.inputs} def={def} showRequiredAsk />
        <NamedListEditor label="outputs" field="output" slug={slug} items={def.outputs} def={def} showRequiredAsk={false} />
        <NamedListEditor label="vars" field="var" slug={slug} items={def.vars} def={def} showRequiredAsk={false} />
      </Disclosure>

      <Disclosure title="Settings" summary={settings.length === 0 ? 'none' : String(settings.length)}>
        {settings.length === 0
          ? <span className="text-body text-fg-faint">Nothing set beyond the defaults.</span>
          : (
            <div className="flex flex-col gap-xs">
              {settings.map(([name, value], i) => (
                <Fragment key={name}>
                  {i > 0 && <Divider placement="row" className="mx-0" />}
                  <Row name={name} value={value} />
                </Fragment>
              ))}
            </div>
          )}
      </Disclosure>

      {adding
        ? <AddStep slug={slug} def={def} selectedId={lastSelected} rows={rows} onAdded={(id) => { setAdding(false); onStepAdded(id); }} />
        : (
          <Button variant="secondary" size="compact" onClick={() => setAdding(true)}>
            <span className="flex items-center gap-2xs"><Plus size={ICON.inline} strokeWidth={1.5} /> Add a step</span>
          </Button>
        )}
    </>
  );
}

export function StepInspector({
  def, slug, step, selected, problems, generalProblems, rows, lastRunDetail, onStepAdded, onStepDeleted, onSelect, onBack,
}: {
  def: WorkflowDefinition;
  slug: string;
  /** the selected step, or null for the definition's own facts */
  step: WorkflowStep | null;
  /** the canvas's own selection id — kept even when it resolves to nothing
   *  (a stale click), so "add a step" can still default its `after` */
  selected: string | null;
  /** this step's own validation messages — empty when `step` is null */
  problems: string[];
  /** messages that name no step — shown on the definition view */
  generalProblems: string[];
  rows: WorkflowAreaRows;
  /** the run the page knows about, for "Last run" */
  lastRunDetail?: WorkflowRunDetail;
  onStepAdded: (id: string) => void;
  onStepDeleted: () => void;
  /** the outline's rows select a step on the canvas */
  onSelect: (id: string) => void;
  /** leave the step and show the workflow overview again */
  onBack: () => void;
}) {
  return (
    <Card
      as="aside" dense
      aria-label="step inspector"
      className="flex w-full shrink-0 flex-col gap-lg overflow-y-auto lg:w-80"
    >
      {step
        ? (
          <StepView
            key={step.id} step={step} def={def} slug={slug} problems={problems} rows={rows}
            lastRun={lastAttempt(lastRunDetail, step.id)} onDeleted={onStepDeleted} onSelect={onSelect} onBack={onBack}
          />
        )
        : (
          <DefinitionView
            def={def} slug={slug} stepCount={(def.steps ?? []).length} problems={generalProblems}
            lastSelected={selected} rows={rows} onStepAdded={onStepAdded} onSelect={onSelect}
          />
        )}
    </Card>
  );
}
