/**
 * DROPDOWN — the one single-choice picker. It replaces the native `<select>`
 * wherever a screen wants a control that looks like the rest of the app
 * instead of opening the OS menu.
 *
 * Anatomy (the select-only combobox of the WAI-ARIA authoring practices, which
 * is also the shape of Meta's Astryx Select — I could not read Astryx's own
 * page, so this follows the pattern both are built on):
 *  - a TRIGGER showing the current label and a chevron, `role="combobox"`
 *    with `aria-haspopup="listbox"`, `aria-expanded` and, while open,
 *    `aria-controls` + `aria-activedescendant`;
 *  - a POPOVER (`AnchoredPopover`: the shared raised surface, the shared
 *    dialog-scale motion, exit faster than enter, reduced motion handled
 *    globally) holding a `role="listbox"` of `role="option"` rows, the chosen
 *    one carrying a check mark and `aria-selected`.
 *
 * Focus never leaves the trigger. The highlighted row is announced through
 * `aria-activedescendant`, so a dropdown inside a dialog cannot lose its
 * focus to the dialog's own handling, and "focus returns to the trigger" is
 * true by construction for every way of closing.
 *
 * Keys: ArrowDown / ArrowUp / Enter / Space open it on the chosen row;
 * open, Arrow keys move, Home / End jump, Enter / Space choose, Escape closes
 * (through `overlay.close`, so inside a dialog only the dropdown closes),
 * Tab closes. A printable key type-aheads to the next label starting with it
 * (closed: it chooses, as a native select does).
 */

import { Check, ChevronDown } from 'lucide-react';
import { Fragment, useId, useRef, useState, type KeyboardEvent } from 'react';
import { AnchoredPopover } from './AnchoredPopover';
import { MIN_H, type ControlSize } from './Button';
import { Field, controlClass } from './Field';
import { ICON } from './icons';

export interface DropdownOption {
  value: string;
  label: string;
  /** a heading shown above the first option of each run of the same group */
  group?: string;
  /** hover hint */
  title?: string;
  /** shown but not choosable */
  disabled?: boolean;
}

export interface DropdownProps {
  options: DropdownOption[];
  value: string;
  onChange: (value: string) => void;
  /** visible label above the control (Field chrome) */
  label?: string;
  /** the accessible name when there is no visible label */
  'aria-label'?: string;
  'aria-labelledby'?: string;
  /** monospace value text, for ids, paths and models */
  mono?: boolean;
  /** the quieter ink, for a value that is only the default */
  muted?: boolean;
  size?: ControlSize;
  className?: string;
  id?: string;
  disabled?: boolean;
}

/** typed letters belong to one search only if they come this close together */
const TYPEAHEAD_MS = 600;

export function Dropdown({
  options, value, onChange, label, 'aria-label': ariaLabel, 'aria-labelledby': labelledBy, mono, muted,
  size = 'compact', className, id, disabled,
}: DropdownProps) {
  const auto = useId();
  const fid = id ?? auto;
  const listId = `${fid}-list`;
  const optId = (i: number) => `${fid}-opt-${i}`;
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [width, setWidth] = useState(0);
  const typed = useRef({ text: '', at: 0 });

  const selected = Math.max(0, options.findIndex((o) => o.value === value));
  const current = options.find((o) => o.value === value);
  const wrapped = !!label;

  const openList = () => {
    if (disabled) return;
    setActive(selected);
    setWidth(triggerRef.current?.offsetWidth ?? 0);
    setOpen(true);
  };
  const close = () => { setOpen(false); triggerRef.current?.focus(); };
  const choose = (i: number) => {
    const o = options[i];
    if (o?.disabled) return;
    if (o && o.value !== value) onChange(o.value);
    close();
  };
  const move = (i: number) => {
    const next = Math.max(0, Math.min(options.length - 1, i));
    setActive(next);
    document.getElementById(optId(next))?.scrollIntoView?.({ block: 'nearest' });
  };

  /** the index of the next label starting with what has been typed, or -1 */
  const search = (key: string, from: number) => {
    const now = Date.now();
    const t = typed.current;
    t.text = now - t.at > TYPEAHEAD_MS ? key : t.text + key;
    t.at = now;
    const text = t.text.toLowerCase();
    // one letter repeated walks the matches; a word narrows on the same row
    const start = text.length === 1 ? from + 1 : from;
    for (let k = 0; k < options.length; k++) {
      const i = (start + k) % options.length;
      if (options[i].label.toLowerCase().startsWith(text)) return i;
    }
    return -1;
  };

  const onKeyDown = (e: KeyboardEvent<HTMLButtonElement>) => {
    if (disabled || e.altKey || e.ctrlKey || e.metaKey) return;
    const printable = e.key.length === 1 && e.key !== ' ';
    if (!open) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === ' ') {
        e.preventDefault(); openList();
      } else if (printable) {
        const hit = search(e.key, selected);
        if (hit >= 0) onChange(options[hit].value);
      }
      return;
    }
    if (e.key === 'ArrowDown') { e.preventDefault(); move(active + 1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); move(active - 1); }
    else if (e.key === 'Home') { e.preventDefault(); move(0); }
    else if (e.key === 'End') { e.preventDefault(); move(options.length - 1); }
    else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); choose(active); }
    else if (e.key === 'Tab') setOpen(false);
    else if (printable) {
      const hit = search(e.key, active);
      if (hit >= 0) move(hit);
    }
  };

  return (
    <Field id={fid} label={label} className={className}>
      <button
        ref={triggerRef}
        id={fid}
        type="button"
        role="combobox"
        data-value={value}
        aria-label={ariaLabel}
        aria-labelledby={labelledBy}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open ? optId(active) : undefined}
        disabled={disabled}
        onClick={() => { if (open) close(); else openList(); }}
        onKeyDown={onKeyDown}
        className={`${controlClass(size, mono, wrapped ? undefined : className, muted)} flex items-center justify-between gap-sm text-left transition hover:bg-hover`}
      >
        <span className="min-w-0 flex-1 truncate">{current?.label ?? ''}</span>
        <ChevronDown size={ICON.control} strokeWidth={1.5} aria-hidden className="shrink-0 text-fg-muted" />
      </button>
      <AnchoredPopover
        anchor={triggerRef}
        open={open}
        minWidth={Math.max(width, 160)}
        onClose={(reason) => { if (reason === 'escape') close(); else setOpen(false); }}
      >
        <div id={listId} role="listbox" aria-label={label ?? ariaLabel} aria-labelledby={label ? undefined : labelledBy} className="flex flex-col gap-3xs p-2xs">
          {options.map((o, i) => (
            <Fragment key={o.value}>
            {o.group && o.group !== options[i - 1]?.group && (
              <div role="presentation" className="px-sm pb-3xs pt-xs font-mono text-label uppercase text-fg-faint">{o.group}</div>
            )}
            <div
              id={optId(i)}
              role="option"
              data-value={o.value}
              aria-selected={i === selected}
              aria-disabled={o.disabled || undefined}
              title={o.title}
              // keep focus on the trigger when a row is pressed
              onMouseDown={(e) => e.preventDefault()}
              onMouseMove={() => { if (i !== active) setActive(i); }}
              onClick={() => choose(i)}
              className={`vori-tap-min flex ${o.disabled ? 'cursor-not-allowed opacity-50' : 'cursor-pointer'} items-center gap-sm rounded-sm px-sm py-xs text-body ${MIN_H[size]} ${i === active ? 'bg-hover' : ''} ${i === selected ? 'font-medium text-fg' : 'text-fg-muted'}`}
            >
              <span className="min-w-0 flex-1 truncate">{o.label}</span>
              {i === selected && <Check size={ICON.control} strokeWidth={1.5} aria-hidden className="shrink-0 text-fg" />}
            </div>
            </Fragment>
          ))}
        </div>
      </AnchoredPopover>
    </Field>
  );
}
