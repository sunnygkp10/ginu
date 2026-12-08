/**
 * A plain add/remove chip field (agentswrite, task 14) — the Agents
 * builder's products/tools/integrations/skills fields are all this same
 * primitive, type in a value and press Enter to add, × to remove. No
 * cross-linking or autocomplete against another area's own list
 * (decision 18 — out of scope for now).
 */
import { TextField } from '../../components/Field';
import { useState } from 'react';
import { Tag } from '../../components/Tag';

export function ChipField({ label, values, onChange, placeholder }: {
  label: string;
  values: string[];
  onChange: (next: string[]) => void;
  placeholder?: string;
}) {
  const [draft, setDraft] = useState('');

  const add = () => {
    const v = draft.trim();
    if (!v || values.includes(v)) { setDraft(''); return; }
    onChange([...values, v]);
    setDraft('');
  };

  const remove = (v: string) => onChange(values.filter((x) => x !== v));

  return (
    <div className="flex flex-col gap-xs">
      <span className="font-mono text-label uppercase text-fg-faint">{label}</span>
      <div className="flex flex-wrap items-center gap-xs">
        {values.map((v) => (
          <Tag key={v} verbatim className="gap-2xs">
            {v}
            <button
              type="button" onClick={() => remove(v)} aria-label={`remove ${v}`}
              className="text-fg-faint transition-colors duration-swap hover:text-fg"
            >
              ×
            </button>
          </Tag>
        ))}
        <TextField
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add(); } }}
          onBlur={add}
          placeholder={placeholder ?? '+ add'}
          className="min-w-24 flex-1" mono
        />
      </div>
    </div>
  );
}
