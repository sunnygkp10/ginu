/**
 * INLINE FIELD — a value that reads as text and becomes its control on click.
 *
 * A record's properties (who does it, priority, due, category) are settled
 * facts first and editable second, so each one is a plain row: the name in
 * `--fg-muted`, the value in `--fg`, no border, no chevron. An empty value
 * reads "None" in `--fg-faint`, never as an empty input.
 *
 * When `editable`, hovering or focusing the row shows the soft hover fill and
 * a small pencil, and clicking it (or Enter / Space on it) swaps the value for
 * the caller's control, focused and — for a `Dropdown` — open. Choosing a value
 * (the caller calls `close`), Escape, or focus leaving the row returns it to
 * text. Escape is stopped here so it never also closes a dialog around it.
 * When not editable the row is the same picture with no hover, no pencil and
 * nothing to focus: the honest read-only state, as Shortcuts draws a fixed key.
 *
 * The control is the caller's (`Dropdown`, `TextField` …) so this component
 * owns only the read/edit switch and never a field's look. Tab from an editing
 * row lands on the next row's read button; Enter opens it.
 */

import { Pencil } from 'lucide-react';
import { useEffect, useRef, useState, type FocusEvent, type KeyboardEvent, type ReactNode } from 'react';
import { ICON } from './icons';

export interface InlineFieldProps {
  /** the row's name, also the accessible name of its edit button */
  label: string;
  /** the value as text; empty (null, undefined, '' or false) reads as `emptyLabel` */
  value: ReactNode;
  /** what an empty value says (default "None") */
  emptyLabel?: string;
  /** false: read-only — no hover, no pencil, nothing to focus */
  editable?: boolean;
  /** the control that replaces the value while editing; `close` returns to text */
  editor?: (api: { close: () => void }) => ReactNode;
  /** monospace value text, for ids and role names */
  mono?: boolean;
  /** a small icon before the name (the properties list gives each row one) */
  icon?: ReactNode;
  className?: string;
}

const isEmpty = (v: ReactNode) => v === null || v === undefined || v === false || v === '';

export function InlineField({ label, value, emptyLabel = 'None', editable = true, editor, mono, icon, className }: InlineFieldProps) {
  // no control to swap in means there is nothing to edit
  editable = editable && !!editor;
  const [editing, setEditing] = useState(false);
  const rowRef = useRef<HTMLDivElement | null>(null);
  const readRef = useRef<HTMLButtonElement | null>(null);
  const restoreFocus = useRef(false);

  const close = () => { restoreFocus.current = true; setEditing(false); };

  // entering: focus the control, and open it when it is a picker
  useEffect(() => {
    if (!editing) return;
    const control = rowRef.current?.querySelector<HTMLElement>('[role="combobox"], input, textarea');
    control?.focus();
    if (control?.getAttribute('role') === 'combobox') control.click();
  }, [editing]);

  // leaving: hand focus back to the read button so keyboard flow carries on
  useEffect(() => {
    if (editing || !restoreFocus.current) return;
    restoreFocus.current = false;
    readRef.current?.focus();
  }, [editing]);

  // a row that stopped being editable (the task started) falls back to text
  useEffect(() => { if (!editable) setEditing(false); }, [editable]);

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (editing && e.key === 'Escape') { e.stopPropagation(); close(); }
  };
  const onBlur = (e: FocusEvent<HTMLDivElement>) => {
    if (!editing) return;
    const next = e.relatedTarget as Node | null;
    if (next && rowRef.current?.contains(next)) return;
    setEditing(false);
  };

  const text = isEmpty(value)
    ? <span className="text-fg-faint">{emptyLabel}</span>
    : <span className={`min-w-0 break-words text-fg${mono ? ' font-mono' : ''}`}>{value}</span>;

  return (
    <div ref={rowRef} role="group" aria-label={label} onKeyDown={onKeyDown} onBlur={onBlur}
         className={`grid grid-cols-[132px_1fr] items-center gap-x-lg text-body${className ? ` ${className}` : ''}`}>
      <span className="flex min-w-0 items-center gap-sm text-fg-muted">
        {icon && <span aria-hidden className="flex shrink-0 text-fg-faint">{icon}</span>}
        <span className="min-w-0 truncate">{label}</span>
      </span>
      {editing ? (
        <div className="min-w-0">{editor?.({ close })}</div>
      ) : editable ? (
        <button ref={readRef} type="button" aria-label={`edit ${label}`} onClick={() => setEditing(true)}
                className="group -mx-xs flex min-h-8 min-w-0 items-center gap-sm rounded-sm px-xs text-left transition hover:bg-hover-soft focus-visible:bg-hover-soft">
          {text}
          <Pencil aria-hidden size={ICON.micro} strokeWidth={1.5}
                  className="ml-auto shrink-0 text-fg-faint md:opacity-0 md:group-hover:opacity-100 md:group-focus-visible:opacity-100" />
        </button>
      ) : (
        <div className="flex min-h-8 min-w-0 items-center">{text}</div>
      )}
    </div>
  );
}
