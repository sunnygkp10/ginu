/**
 * A radio group whose options each state their own consequence in words
 * (agentswrite, task 14) — the Agents builder's tier and mandate pickers
 * are two independent instances of this, never a combined slot picker
 * (decision 7: all nine tier×mandate pairs are legal).
 */
export interface RadioOption<T extends string> {
  value: T;
  label: string;
  /** the consequence, stated plainly — e.g. "read-only — the harness
   *  refuses its edits, not just the prompt" */
  note: string;
}

export function RadioGroup<T extends string>({ name, options, value, onChange }: {
  name: string;
  options: readonly RadioOption<T>[];
  value: T;
  onChange: (v: T) => void;
}) {
  return (
    <div role="radiogroup" aria-label={name} className="flex flex-col gap-xs">
      {options.map((opt) => {
        const checked = opt.value === value;
        return (
          <label
            key={opt.value}
            className="flex cursor-pointer items-start gap-md rounded-sm border px-sm py-sm transition-colors duration-swap"
            style={{ borderColor: checked ? 'var(--fg)' : 'var(--line)' }}
          >
            <input
              type="radio"
              name={name}
              checked={checked}
              onChange={() => onChange(opt.value)}
              className="mt-3xs shrink-0"
            />
            <span className="flex flex-col gap-3xs">
              <span className="font-mono text-body font-medium text-fg">{opt.label}</span>
              <span className="text-label text-fg-faint">{opt.note}</span>
            </span>
          </label>
        );
      })}
    </div>
  );
}
