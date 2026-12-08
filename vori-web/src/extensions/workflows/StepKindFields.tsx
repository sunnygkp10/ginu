/**
 * The per-kind fields of one step, editable (`workflowedit`, task 70) —
 * the switch this file owns is written against the same per-kind tables
 * `vori/extensions/workflow_validate.py` and its per-kind modules
 * (`workflow_step_agent.py`, `workflow_checkpoint.py`,
 * `workflow_steps_control.py`, `workflow_call.py`,
 * `workflow_step_subflow.py`, `workflow_step_io.py`) hold, so nothing
 * offered here can produce a shape those modules would refuse by
 * construction (an `output` is a yes/no, not text; a `capture` is one of
 * three words, not free text; a checkpoint option is `{id, label}`, not a
 * bare string). Every text field that can carry a `{{…}}` reference goes
 * through `ExpressionField`; every field that names another step goes
 * through `StepPicker`, scoped to the step's own edge scope
 * (`graph.siblingSteps`); every field that names another area's item goes
 * through `SlugPicker`.
 *
 * The generic envelope (title, `next`, retry/timeout/on-error, `set`/
 * `append`, `arms`) is `StepInspector.tsx`'s own business, not this
 * file's — this switch renders only what is specific to `step.kind`.
 */
import { Plus, X } from 'lucide-react';
import type { ReactNode } from 'react';
import { ExpressionField } from './ReferencePicker';
import { COMPARATOR_NAMES, UNARY_COMPARATORS, type ComparatorName } from './comparators';
import {
  EditableNumber, EditableSelect, EditableText, FieldRow, KeyValueEditor, StepPicker,
  SlugPicker, entriesToMap, mapToEntries,
} from './fields';
import { siblingSteps, type BranchCase, type StepCondition, type WorkflowDefinition, type WorkflowStep } from './graph';
import type { WorkflowAreaRows } from './types';
import { ICON } from '../../components/icons'

function str(v: unknown): string {
  return typeof v === 'string' ? v : '';
}

function num(v: unknown): number | undefined {
  return typeof v === 'number' ? v : undefined;
}

function IconButton({ onClick, label, children }: {
  onClick: () => void; label: string; children: ReactNode;
}) {
  return (
    <button
      type="button" onClick={onClick} aria-label={label}
      className="shrink-0 rounded-sm border border-line p-2xs text-fg-faint transition-colors duration-micro hover:text-fg"
    >
      {children}
    </button>
  );
}

const YES_NO = [{ value: 'yes', label: 'yes' }, { value: 'no', label: 'no' }] as const;

/** Unset reads the same as `no` — `workflow_step_agent._check_output_field`
 *  only objects to `output` being present and neither `true` nor `false`,
 *  so there is nothing a third "unset" option would mean that `no`
 *  doesn't already cover, and offering one just for absence would be a
 *  choice with no distinguishable effect. */
function YesNo({ value, onCommit }: { value: unknown; onCommit: (next: boolean) => void }) {
  return (
    <EditableSelect
      value={value === true ? 'yes' : 'no'}
      options={YES_NO}
      onCommit={(v) => onCommit(v === 'yes')}
    />
  );
}

function CaseRow({ index, caseValue, siblings, def, stepId, onChange, onRemove }: {
  index: number; caseValue: BranchCase; siblings: { id: string; title: string }[];
  def: WorkflowDefinition; stepId: string;
  onChange: (next: BranchCase) => void; onRemove: () => void;
}) {
  const when: StepCondition = caseValue.when ?? {};
  const unary = typeof when.op === 'string' && UNARY_COMPARATORS.has(when.op);
  return (
    <div className="flex flex-col gap-xs rounded-sm border border-line p-sm">
      <div className="flex items-center gap-xs">
        <span className="font-mono text-label text-fg-faint">case {index + 1}</span>
        <span className="flex-1" />
        <IconButton onClick={onRemove} label="remove this case"><X size={ICON.inline} strokeWidth={1.5} /></IconButton>
      </div>
      <ExpressionField
        value={str(when.left)} stepId={stepId} def={def} placeholder="left side"
        onCommit={(v) => onChange({ ...caseValue, when: { ...when, left: v } })}
      />
      <EditableSelect
        value={when.op as ComparatorName | undefined}
        options={COMPARATOR_NAMES.map((n) => ({ value: n, label: n }))}
        onCommit={(op) => onChange({ ...caseValue, when: { ...when, op } })}
        allowEmpty emptyLabel="comparator…"
      />
      {!unary && (
        <ExpressionField
          value={str(when.right)} stepId={stepId} def={def} placeholder="right side"
          onCommit={(v) => onChange({ ...caseValue, when: { ...when, right: v } })}
        />
      )}
      <StepPicker
        value={caseValue.next} steps={siblings} excludeId={stepId}
        emptyLabel="— where this case goes —"
        onCommit={(next) => onChange({ ...caseValue, next })}
      />
    </div>
  );
}

interface CheckpointOption { id: string; label: string; detail?: string }

function CheckpointOptions({ step, siblings, commit }: {
  step: WorkflowStep; siblings: { id: string; title: string }[];
  commit: (patch: Record<string, unknown>) => void;
}) {
  const options: CheckpointOption[] = Array.isArray(step.options)
    ? (step.options as unknown[]).filter(
        (o): o is CheckpointOption => Boolean(o) && typeof o === 'object')
    : [];
  const outputs = (step.outputs && typeof step.outputs === 'object' ? step.outputs : {}) as Record<string, string>;

  const setOption = (i: number, patch: Partial<CheckpointOption>) => {
    const next = [...options]; next[i] = { ...next[i], ...patch };
    commit({ options: next });
  };
  const removeOption = (i: number) => {
    const removed = options[i];
    const nextOutputs = { ...outputs };
    if (removed) delete nextOutputs[removed.id];
    commit({ options: options.filter((_, idx) => idx !== i), outputs: nextOutputs });
  };
  const setTarget = (optId: string, target: string | undefined) => {
    const next = { ...outputs };
    if (target) next[optId] = target; else delete next[optId];
    commit({ outputs: next });
  };

  return (
    <FieldRow label="options">
      <div className="flex flex-col gap-sm">
        {options.map((o, i) => (
          <div key={i} className="flex flex-col gap-xs rounded-sm border border-line p-sm">
            <div className="flex items-center gap-xs">
              <EditableText value={o.id} onCommit={(id) => setOption(i, { id })} placeholder="id — what an answer names" />
              <IconButton onClick={() => removeOption(i)} label="remove option"><X size={ICON.inline} strokeWidth={1.5} /></IconButton>
            </div>
            <EditableText value={o.label} onCommit={(label) => setOption(i, { label })} placeholder="label — what gets said" />
            <StepPicker
              value={outputs[o.id]} steps={siblings}
              emptyLabel="— where this option goes —"
              onCommit={(target) => setTarget(o.id, target)}
            />
          </div>
        ))}
        <IconButton onClick={() => commit({ options: [...options, { id: '', label: '' }] })} label="add an option">
          <Plus size={ICON.inline} strokeWidth={1.5} />
        </IconButton>
      </div>
    </FieldRow>
  );
}

export function StepKindFields({ step, def, commit, rows }: {
  step: WorkflowStep;
  def: WorkflowDefinition;
  commit: (patch: Record<string, unknown>) => void;
  rows: WorkflowAreaRows;
}) {
  const { agents, skills, integrations, surfaces, workflows, triggers } = rows;
  const siblings = siblingSteps(def, step.id);

  switch (step.kind) {
    case 'agent':
      return (
        <>
          <FieldRow label="agent">
            <SlugPicker value={str(step.agent)} rows={agents} placeholder="which agent"
                       onCommit={(v) => commit({ agent: v })} />
          </FieldRow>
          <FieldRow label="prompt">
            <ExpressionField value={str(step.prompt)} stepId={step.id} def={def} multiline
                            onCommit={(v) => commit({ prompt: v })} />
          </FieldRow>
          <FieldRow label="mode">
            <EditableSelect
              value={step.mode as 'worker' | 'inline' | undefined}
              options={[
                { value: 'worker', label: 'worker — a real task on the board' },
                { value: 'inline', label: 'inline — no tools, no worktree' },
              ]}
              allowEmpty emptyLabel="default — worker"
              onCommit={(v) => commit({ mode: v })}
            />
          </FieldRow>
          <FieldRow label="output"><YesNo value={step.output} onCommit={(v) => commit({ output: v })} /></FieldRow>
          <FieldRow label="surface">
            <SlugPicker value={str(step.surface)} rows={surfaces} placeholder="optional"
                       onCommit={(v) => commit({ surface: v || null })} />
          </FieldRow>
        </>
      );

    case 'skill':
      return (
        <>
          <FieldRow label="skill">
            <SlugPicker value={str(step.skill)} rows={skills} placeholder="which skill"
                       onCommit={(v) => commit({ skill: v })} />
          </FieldRow>
          <FieldRow label="extra instruction">
            <ExpressionField value={str(step.prompt)} stepId={step.id} def={def} multiline
                            onCommit={(v) => commit({ prompt: v })} />
          </FieldRow>
          <FieldRow label="output"><YesNo value={step.output} onCommit={(v) => commit({ output: v })} /></FieldRow>
          <FieldRow label="surface">
            <SlugPicker value={str(step.surface)} rows={surfaces} placeholder="optional"
                       onCommit={(v) => commit({ surface: v || null })} />
          </FieldRow>
        </>
      );

    case 'checkpoint':
      return (
        <>
          <FieldRow label="ask">
            <ExpressionField value={str(step.ask)} stepId={step.id} def={def} multiline
                            onCommit={(v) => commit({ ask: v })} />
          </FieldRow>
          <CheckpointOptions step={step} siblings={siblings} commit={commit} />
          <FieldRow label="surface">
            <SlugPicker value={str(step.surface)} rows={surfaces} placeholder="optional"
                       onCommit={(v) => commit({ surface: v || null })} />
          </FieldRow>
        </>
      );

    case 'branch': {
      const cases: BranchCase[] = Array.isArray(step.cases) ? step.cases : [];
      return (
        <>
          <FieldRow label="cases">
            <div className="flex flex-col gap-sm">
              {cases.map((c, i) => (
                <CaseRow
                  key={i} index={i} caseValue={c} siblings={siblings} def={def} stepId={step.id}
                  onChange={(next) => { const copy = [...cases]; copy[i] = next; commit({ cases: copy }); }}
                  onRemove={() => commit({ cases: cases.filter((_, idx) => idx !== i) })}
                />
              ))}
              <IconButton
                label="add a case"
                onClick={() => commit({ cases: [...cases, { when: { op: 'is' } }] })}
              >
                <Plus size={ICON.inline} strokeWidth={1.5} />
              </IconButton>
            </div>
          </FieldRow>
          <FieldRow label="otherwise">
            <StepPicker
              value={typeof step.else === 'string' ? step.else : undefined}
              steps={siblings} excludeId={step.id} emptyLabel="— none —"
              onCommit={(next) => commit({ else: next ?? null })}
            />
          </FieldRow>
        </>
      );
    }

    case 'loop':
      return (
        <>
          <FieldRow label="over">
            <ExpressionField value={str(step.over)} stepId={step.id} def={def}
                            onCommit={(v) => commit({ over: v })} />
          </FieldRow>
          <FieldRow label="mode">
            <EditableSelect
              value={step.mode as 'sequential' | 'parallel' | undefined}
              options={[{ value: 'sequential', label: 'sequential' }, { value: 'parallel', label: 'parallel' }]}
              allowEmpty emptyLabel="default — sequential"
              onCommit={(v) => commit({ mode: v })}
            />
          </FieldRow>
          <FieldRow label="max items">
            <EditableNumber value={num(step.max)} min={1} placeholder="no limit"
                            onCommit={(v) => commit({ max: v ?? null })} />
          </FieldRow>
          <FieldRow label="parallel max">
            <EditableNumber value={num(step.parallel_max)} min={1} placeholder="1 at a time"
                            onCommit={(v) => commit({ parallel_max: v ?? null })} />
          </FieldRow>
          <FieldRow label="on item error">
            <EditableSelect
              value={step.on_item_error as 'stop' | 'skip' | 'collect' | undefined}
              options={[{ value: 'stop', label: 'stop' }, { value: 'skip', label: 'skip' }, { value: 'collect', label: 'collect' }]}
              allowEmpty emptyLabel="default — stop"
              onCommit={(v) => commit({ on_item_error: v })}
            />
          </FieldRow>
        </>
      );

    case 'call':
      return (
        <>
          <FieldRow label="integration">
            <SlugPicker value={str(step.integration)} rows={integrations} placeholder="which integration"
                       onCommit={(v) => commit({ integration: v })} />
          </FieldRow>
          <FieldRow label="run">
            <ExpressionField value={str(step.run)} stepId={step.id} def={def} multiline
                            onCommit={(v) => commit({ run: v })} />
          </FieldRow>
          <FieldRow label="capture">
            <EditableSelect
              value={step.capture as 'text' | 'json' | 'none' | undefined}
              options={[{ value: 'text', label: 'text' }, { value: 'json', label: 'json' }, { value: 'none', label: 'none' }]}
              allowEmpty emptyLabel="default — text"
              onCommit={(v) => commit({ capture: v })}
            />
          </FieldRow>
          <FieldRow label="working directory">
            <EditableText value={str(step.cwd)} placeholder="default — the session workspace"
                         onCommit={(v) => commit({ cwd: v || null })} />
          </FieldRow>
        </>
      );

    case 'subflow': {
      const inputs = mapToEntries(step.inputs as Record<string, unknown> | undefined);
      return (
        <>
          <FieldRow label="workflow">
            <SlugPicker
              value={str(step.workflow)} placeholder="which workflow"
              rows={workflows.filter((w) => w.slug !== def.slug)}
              onCommit={(v) => commit({ workflow: v })}
            />
          </FieldRow>
          <KeyValueEditor
            label="inputs" entries={inputs} namePlaceholder="input name" addLabel="bind an input"
            onChange={(next) => commit({ inputs: entriesToMap(next) })}
            renderValue={(v, onCommit) => (
              <ExpressionField value={v} stepId={step.id} def={def} onCommit={onCommit} />
            )}
          />
        </>
      );
    }

    case 'notify':
      return (
        <>
          <FieldRow label="message">
            <ExpressionField value={str(step.message)} stepId={step.id} def={def} multiline
                            onCommit={(v) => commit({ message: v })} />
          </FieldRow>
          <FieldRow label="channel">
            <EditableSelect
              value={step.channel as 'direct' | 'model' | undefined}
              options={[
                { value: 'direct', label: 'direct — said exactly as written' },
                { value: 'model', label: 'model — folded into Ginu’s own words' },
              ]}
              allowEmpty emptyLabel="default — direct"
              onCommit={(v) => commit({ channel: v })}
            />
          </FieldRow>
          <FieldRow label="surface">
            <SlugPicker value={str(step.surface)} rows={surfaces} placeholder="optional — a component to show alongside"
                       onCommit={(v) => commit({ surface: v || null })} />
          </FieldRow>
        </>
      );

    case 'wait': {
      const forKind = step.for as 'duration' | 'until' | 'trigger' | undefined;
      return (
        <>
          <FieldRow label="waits for">
            <EditableSelect
              value={forKind}
              options={[
                { value: 'duration', label: 'a duration' },
                { value: 'until', label: 'an absolute time' },
                { value: 'trigger', label: 'a trigger firing' },
              ]}
              allowEmpty emptyLabel="choose…"
              onCommit={(v) => commit({ for: v })}
            />
          </FieldRow>
          {forKind === 'duration' && (
            <FieldRow label="seconds">
              <ExpressionField
                value={typeof step.seconds === 'number' ? String(step.seconds) : str(step.seconds)}
                stepId={step.id} def={def} placeholder="a number of seconds, or a {{...}} reference"
                onCommit={(v) => commit({ seconds: /^\d+(\.\d+)?$/.test(v.trim()) ? Number(v.trim()) : v })}
              />
            </FieldRow>
          )}
          {forKind === 'until' && (
            <FieldRow label="at">
              <EditableText value={str(step.at)} placeholder="YYYY-MM-DDTHH:MM:SSZ"
                           onCommit={(v) => commit({ at: v })} />
            </FieldRow>
          )}
          {forKind === 'trigger' && (
            <FieldRow label="trigger">
              <SlugPicker value={str(step.trigger)} rows={triggers} placeholder="which trigger"
                         onCommit={(v) => commit({ trigger: v })} />
            </FieldRow>
          )}
        </>
      );
    }

    case 'stop':
      return (
        <>
          <FieldRow label="status">
            <EditableText value={str(step.status)} placeholder="ok, failed, …"
                         onCommit={(v) => commit({ status: v || null })} />
          </FieldRow>
          <FieldRow label="message">
            <EditableText value={str(step.message)} placeholder="optional"
                         onCommit={(v) => commit({ message: v || null })} />
          </FieldRow>
        </>
      );

    default:
      return null;
  }
}
