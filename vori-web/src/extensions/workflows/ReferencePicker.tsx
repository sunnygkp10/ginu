import { Sheet } from '../../components/Sheet';
import { Presence } from '../../components/Presence';
/**
 * A field that reads or writes a `{{…}}` expression (`workflowedit`, task
 * 70) — the "pick a reference" half of the brief, so nobody hand-types
 * `{{steps.triage.json.severity}}` and gets a character wrong. Built from
 * `referenceScope.availableReferences`, which only ever offers a reference
 * the save-time checker (task 57) will accept.
 *
 * the field is a plain controlled `TextField`/`TextArea`; the picker is a small `{}`
 * button beside it that opens a grouped list. Clicking an item inserts
 * `{{expr}}` at the caret without stealing focus from the field — every
 * picker button is `onMouseDown={preventDefault}` so the field never blurs
 * on the way to being edited, which is also what stops that click from
 * firing the field's own on-blur commit before the insertion lands.
 */
import { useEffect, useRef, useState } from 'react';
import type { ChangeEvent, Ref } from 'react';
import { availableReferences, type RefGroup } from './referenceScope';
import type { WorkflowDefinition } from './graph';
import { TextArea, TextField } from '../../components/Field';

function insertAt(value: string, start: number, end: number, text: string): { next: string; caret: number } {
  const next = value.slice(0, start) + text + value.slice(end);
  return { next, caret: start + text.length };
}

function Picker({ groups, onPick }: { groups: RefGroup[]; onPick: (expr: string) => void }) {
  if (groups.length === 0) {
    return (
      <div className="w-64 p-sm text-body text-fg-faint">
        nothing declared yet to reference — add an input, a var, or another step first
      </div>
    );
  }
  return (
    <div className="max-h-72 w-72 overflow-y-auto p-2xs">
      {groups.map((group) => (
        <div key={group.title} className="flex flex-col">
          <span className="px-sm py-2xs font-mono text-label uppercase text-fg-faint">{group.title}</span>
          {group.items.map((item) => (
            <button
              key={item.expr}
              type="button"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => onPick(item.expr)}
              className="flex flex-col items-start rounded-sm px-sm py-2xs text-left transition-colors duration-micro hover:bg-hover"
            >
              <span className="truncate text-body text-fg">{item.label}</span>
              <span className="truncate font-mono text-label text-fg-faint">{item.expr}</span>
            </button>
          ))}
        </div>
      ))}
    </div>
  );
}

/** A single-line or multiline field with a reference picker attached,
 *  committing on blur — same on-blur-as-an-ordinary-act discipline every
 *  other field in the inspector follows. `stepId` is `null` for a
 *  definition-level field (an input's own default, say). */
export function ExpressionField({ value, onCommit, stepId, def, placeholder, multiline }: {
  value: string;
  onCommit: (next: string) => void;
  stepId: string | null;
  def: WorkflowDefinition;
  placeholder?: string;
  multiline?: boolean;
}) {
  const [draft, setDraft] = useState(value);
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLInputElement | HTMLTextAreaElement | null>(null);
  const wrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => setDraft(value), [value]);

  useEffect(() => {
    if (!open) return;
    const onDocMouseDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDocMouseDown);
    return () => document.removeEventListener('mousedown', onDocMouseDown);
  }, [open]);

  const commitIfChanged = (next: string) => {
    if (next !== value) onCommit(next);
  };

  const pick = (expr: string) => {
    const el = ref.current;
    const start = el?.selectionStart ?? draft.length;
    const end = el?.selectionEnd ?? draft.length;
    const { next, caret } = insertAt(draft, start, end, expr);
    setDraft(next);
    setOpen(false);
    // Focus never left the field (the picker button prevented its own
    // mousedown default), so this is a same-field caret move, not a
    // refocus — and it means blur still fires normally afterwards to
    // commit, the same as typing the reference by hand would.
    requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(caret, caret);
    });
  };

  const groups = availableReferences(def, stepId);
  const commonProps = {
    value: draft,
    onChange: (e: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setDraft(e.target.value),
    onBlur: () => commitIfChanged(draft),
    placeholder,
    mono: multiline,
  };

  return (
    <div ref={wrapRef} className="relative flex items-start gap-xs">
      {multiline
        ? <TextArea ref={ref as Ref<HTMLTextAreaElement>} rows={3} {...commonProps} />
        : <TextField ref={ref as Ref<HTMLInputElement>} {...commonProps} />}
      <button
        type="button"
        aria-label="insert a reference"
        onMouseDown={(e) => e.preventDefault()}
        onClick={() => setOpen((v) => !v)}
        className="shrink-0 rounded-sm border border-line px-xs py-2xs font-mono text-label text-fg-faint transition-colors duration-micro hover:text-fg"
      >
        {'{}'}
      </button>
      <Presence>{open && (
        <Sheet level="overlay" className="absolute right-0 top-full z-10 mt-2xs">
          <Picker groups={groups} onPick={pick} />
        </Sheet>
      )}</Presence>
    </div>
  );
}
