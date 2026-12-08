/**
 * Plain (non-reference) editable primitives for the step inspector
 * (`workflowedit`, task 70) — text, a number, a closed choice, and a step
 * picker, each committing on blur (a `<select>` commits on change; there
 * is no "half-chosen" state for a dropdown the way there is for typed
 * text). None of these call a verb themselves — the caller decides what
 * "commit" means, the same separation `EnableToggle` draws between firing
 * `onToggle` and actually writing anything.
 */
import { Pencil, Plus, X } from 'lucide-react';
import { createContext, useContext, useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import type { ExtensionRow } from 'vori-types';
import { Dropdown } from '../../components/Dropdown';
import { TextField } from '../../components/Field';
import { ICON } from '../../components/icons';
import { IconButton as DsIconButton } from '../../components/IconButton';

/** A labelled row, the inspector's own field layout — matches the read
 *  view's `Row`/`Band` label style (`font-mono text-label uppercase
 *  text-fg-faint`) so a field reads the same whether it is text or an
 *  input. */
const RowLabel = createContext<string | undefined>(undefined);

export function FieldRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-2xs">
      <span className="font-mono text-label uppercase text-fg-faint">{label}</span>
      <RowLabel.Provider value={label}>{children}</RowLabel.Provider>
    </div>
  );
}

/** A small icon-only button — remove a row, add a row — in the app's
 *  ghost-button voice rather than a full `Button` (these sit inline with
 *  a field, not in a footer). */
function IconButton({ onClick, label, children }: {
  onClick: () => void; label: string; children: ReactNode;
}) {
  return (
    <DsIconButton size="compact" variant="ghost" label={label} tooltip={false} onClick={onClick}>
      {children}
    </DsIconButton>
  );
}

/** A text value that reads as plain text and edits on request. Hover (or
 *  focus) shows a pencil; clicking it swaps the text for an input — Enter or
 *  blur saves, Escape puts it back. On a device with no hover the pencil is
 *  simply always shown. The caller's `onCommit` fires only when the text
 *  actually changed, as before. */
export function EditableText({ value, onCommit, placeholder, label, textClass = 'text-body' }: {
  value: string; onCommit: (next: string) => void; placeholder?: string;
  /** names the pencil and the input; falls back to the enclosing `FieldRow`'s label */
  label?: string;
  /** the role class the read text wears (a title may be `text-subhead font-semibold`) */
  textClass?: string;
}) {
  const rowLabel = useContext(RowLabel);
  const name = label ?? rowLabel ?? 'text';
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const cancelled = useRef(false);
  useEffect(() => { if (!editing) setDraft(value); }, [value, editing]);

  const finish = (save: boolean) => {
    if (!editing) return;
    setEditing(false);
    if (save && draft !== value) onCommit(draft);
    else setDraft(value);
  };

  if (editing) {
    return (
      <TextField
        autoFocus
        aria-label={name}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onFocus={(e) => e.currentTarget.select()}
        onKeyDown={(e) => {
          if (e.key === 'Enter') { e.preventDefault(); cancelled.current = false; finish(true); }
          else if (e.key === 'Escape') { e.preventDefault(); cancelled.current = true; finish(false); }
        }}
        onBlur={() => { if (cancelled.current) { cancelled.current = false; return; } finish(true); }}
        placeholder={placeholder}
      />
    );
  }
  return (
    <div className="group flex items-start gap-xs">
      <span className={`min-w-0 whitespace-pre-wrap break-words ${textClass} ${value ? 'text-fg' : 'text-fg-faint'}`}>
        {value || placeholder || '—'}
      </span>
      <DsIconButton
        size="compact" variant="ghost" label={`Edit ${name}`}
        className="shrink-0 transition-opacity duration-micro [@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover:opacity-100 [@media(hover:hover)]:focus-visible:opacity-100"
        onClick={() => { cancelled.current = false; setDraft(value); setEditing(true); }}
      >
        <Pencil size={ICON.micro} strokeWidth={1.5} />
      </DsIconButton>
    </div>
  );
}

export function EditableNumber({ value, onCommit, placeholder, min }: {
  value: number | undefined; onCommit: (next: number | undefined) => void;
  placeholder?: string; min?: number;
}) {
  const [draft, setDraft] = useState(value === undefined ? '' : String(value));
  useEffect(() => setDraft(value === undefined ? '' : String(value)), [value]);
  const commit = () => {
    const trimmed = draft.trim();
    const next = trimmed === '' ? undefined : Number(trimmed);
    if (trimmed !== '' && !Number.isFinite(next)) { setDraft(value === undefined ? '' : String(value)); return; }
    if (next !== value) onCommit(next);
  };
  return (
    <TextField
      type="number" min={min}
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      placeholder={placeholder}
    />
  );
}

export function EditableSelect<T extends string>({ value, options, onCommit, allowEmpty, emptyLabel, 'aria-label': ariaLabel }: {
  'aria-label'?: string;
  value: T | '' | undefined;
  options: readonly { value: T; label: string }[];
  onCommit: (next: T | undefined) => void;
  allowEmpty?: boolean;
  emptyLabel?: string;
}) {
  const rowLabel = useContext(RowLabel);
  return (
    <Dropdown
      aria-label={ariaLabel ?? rowLabel}
      value={value ?? ''}
      onChange={(next) => onCommit(next === '' ? undefined : (next as T))}
      options={[...(allowEmpty ? [{ value: '', label: emptyLabel ?? '—' }] : []), ...options]}
    />
  );
}

/** A dropdown of another step in the same workflow — every `next`, a
 *  branch case's target, a checkpoint output, an error hand-off. */
export function StepPicker({ value, steps, onCommit, excludeId, emptyLabel, 'aria-label': ariaLabel }: {
  'aria-label'?: string;
  value: string | undefined; steps: { id: string; title: string }[];
  onCommit: (next: string | undefined) => void; excludeId?: string; emptyLabel?: string;
}) {
  const rowLabel = useContext(RowLabel);
  const options = steps.filter((s) => s.id !== excludeId);
  return (
    <Dropdown
      aria-label={ariaLabel ?? rowLabel}
      value={value ?? ''}
      onChange={(next) => onCommit(next === '' ? undefined : next)}
      options={[{ value: '', label: emptyLabel ?? '— none —' }, ...options.map((s) => ({ value: s.id, label: s.title }))]}
    />
  );
}

/** A dropdown over another Extensions area's own rows — the agent an
 *  `agent` step names, the integration a `call` step names, and so on.
 *  Free text still works underneath (an item named before it exists is a
 *  warning, not a refusal — see `workflow_validate._check_refs`), so this
 *  is a convenience, not a closed choice: typing a slug this list doesn't
 *  have is still accepted. */
export function SlugPicker({ value, rows, onCommit, placeholder }: {
  value: string; rows: ExtensionRow[]; onCommit: (next: string) => void; placeholder?: string;
}) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  const listId = `slugs-${placeholder ?? 'x'}`;
  return (
    <>
      <TextField
        list={listId}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => { if (draft !== value) onCommit(draft); }}
        placeholder={placeholder}
      />
      <datalist id={listId}>
        {rows.map((r) => <option key={r.slug} value={r.slug}>{r.name}</option>)}
      </datalist>
    </>
  );
}

// ── name/value lists — `set`/`append`, a `subflow` step's `inputs` ────────

export interface KVEntry { name: string; value: string; }

/** `{name: value}` → rows, values coerced to text (`JSON.stringify` for
 *  anything that isn't already a string — `set`/`append` most often hold a
 *  `{{...}}` reference, but a literal number or bool is legal too). */
export function mapToEntries(map: Record<string, unknown> | undefined | null): KVEntry[] {
  return Object.entries(map ?? {}).map(([name, value]) => ({
    name, value: typeof value === 'string' ? value : JSON.stringify(value),
  }));
}

export function entriesToMap(entries: KVEntry[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const e of entries) if (e.name.trim()) out[e.name.trim()] = e.value;
  return out;
}

function KVRow({ entry, onCommitName, onCommitValue, onRemove, namePlaceholder, renderValue }: {
  entry: KVEntry;
  onCommitName: (name: string) => void;
  onCommitValue: (value: string) => void;
  onRemove: () => void;
  namePlaceholder?: string;
  renderValue: (value: string, onCommit: (v: string) => void) => ReactNode;
}) {
  const [name, setName] = useState(entry.name);
  useEffect(() => setName(entry.name), [entry.name]);
  return (
    <div className="flex items-start gap-xs">
      <TextField
        value={name}
        onChange={(e) => setName(e.target.value)}
        onBlur={() => { if (name !== entry.name) onCommitName(name); }}
        placeholder={namePlaceholder ?? 'name'}
        className="w-32 shrink-0"
      />
      <div className="flex-1">{renderValue(entry.value, onCommitValue)}</div>
      <IconButton onClick={onRemove} label="remove"><X size={ICON.inline} strokeWidth={1.5} /></IconButton>
    </div>
  );
}

/** A name/value list — every row committing independently, so removing
 *  one row never disturbs another mid-edit. `renderValue` supplies the
 *  value's own editor (an `ExpressionField` for `set`/`append`, plain text
 *  for a `subflow` step's `inputs`), keeping this file free of a
 *  dependency on the reference picker. */
export function KeyValueEditor({ label, entries, onChange, renderValue, namePlaceholder, addLabel }: {
  label: string;
  entries: KVEntry[];
  onChange: (next: KVEntry[]) => void;
  renderValue: (value: string, onCommit: (v: string) => void) => ReactNode;
  namePlaceholder?: string;
  addLabel?: string;
}) {
  const setName = (i: number, name: string) => {
    const next = [...entries]; next[i] = { ...next[i], name }; onChange(next);
  };
  const setValue = (i: number, value: string) => {
    const next = [...entries]; next[i] = { ...next[i], value }; onChange(next);
  };
  const remove = (i: number) => onChange(entries.filter((_, idx) => idx !== i));
  const add = () => onChange([...entries, { name: '', value: '' }]);
  return (
    <FieldRow label={label}>
      <div className="flex flex-col gap-xs">
        {entries.map((e, i) => (
          <KVRow
            key={`${i}-${e.name}`} entry={e} namePlaceholder={namePlaceholder}
            onCommitName={(name) => setName(i, name)}
            onCommitValue={(value) => setValue(i, value)}
            onRemove={() => remove(i)}
            renderValue={renderValue}
          />
        ))}
        <IconButton onClick={add} label={addLabel ?? 'add'}><Plus size={ICON.inline} strokeWidth={1.5} /></IconButton>
      </div>
    </FieldRow>
  );
}
