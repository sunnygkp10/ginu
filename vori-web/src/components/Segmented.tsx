/**
 * Joined segmented control (export: Live|Archive, density 1|2|3|4,
 * board|list): one bordered rounded box, segments side by side, the active
 * segment in accent-bg with an accent edge.
 *
 * `variant="underline"` is the same control drawn as underline tabs: no box,
 * a rule along the bottom, the selected segment carrying a 2px accent bar. It
 * used to live in engine.css as `.engine-tabs`; the memory brief (second
 * pass, D0) promoted it here so every screen with tabs draws them one way.
 */

import './segmented.css';

export function Segmented<T extends string | number>({ options, value, onChange, format, tabs, variant = 'pill' }: {
  options: readonly T[];
  value: T;
  onChange: (v: T) => void;
  /** how an option renders (e.g. a zoom factor of 1.15 as "115%"); the
   *  option itself — what's compared and passed to onChange — is untouched */
  format?: (v: T) => string;
  /** Optional tab semantics on the same appearance: a real tablist with
   *  aria-controls / aria-selected, a roving tabindex, and Arrow / Home /
   *  End moving the selection. Panels must carry `id="<id>-panel-<opt>"`
   *  and `role="tabpanel"`, and should stay mounted (hidden, not
   *  unmounted) so a draft in one survives a switch. Engine uses this
   *  for its CLI / Workers / Runtime tabs. */
  tabs?: { id: string; label: string };
  /** `pill` (default): the joined box. `underline`: page tabs — Engine and
   *  Memory. Underline is styled entirely by segmented.css so the two
   *  screens cannot drift. */
  variant?: 'pill' | 'underline';
}) {
  const underline = variant === 'underline';
  return (
    <span
      role={tabs ? 'tablist' : undefined}
      aria-label={tabs?.label}
      className={`flex font-mono text-body font-medium ${underline ? 'vori-segmented-underline' : 'overflow-hidden rounded-sm border'}`}
      style={underline ? undefined : { borderColor: 'var(--line)' }}
    >
      {options.map((opt) => (
        <button
          key={String(opt)}
          type="button"
          role={tabs ? 'tab' : undefined}
          aria-pressed={tabs ? undefined : value === opt}
          id={tabs ? `${tabs.id}-tab-${opt}` : undefined}
          aria-controls={tabs ? `${tabs.id}-panel-${opt}` : undefined}
          aria-selected={tabs ? value === opt : undefined}
          tabIndex={tabs ? (value === opt ? 0 : -1) : undefined}
          onClick={() => onChange(opt)}
          onKeyDown={tabs ? (event) => {
            const index = options.indexOf(opt);
            const next = event.key === 'ArrowRight' ? (index + 1) % options.length
              : event.key === 'ArrowLeft' ? (index + options.length - 1) % options.length
              : event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 : -1;
            if (next < 0) return;
            event.preventDefault();
            onChange(options[next]);
            event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next]?.focus();
          } : undefined}
          // finger-sized below md (mobile-view task 17), today's size from
          // md up — the same shape MuteButtons uses; shared, so Tasks'
          // priority picker and Agents' density picker grow on phone too
          className={underline ? 'vori-tap-min' : 'vori-tap-min px-lg py-md transition md:px-md md:py-xs'}
          style={underline ? undefined : {
            background: value === opt ? 'var(--accent-bg)' : 'transparent',
            color: value === opt ? 'var(--fg)' : 'var(--fg-muted)',
            boxShadow: value === opt ? 'inset 0 -2px var(--accent)' : undefined,
          }}
        >
          {format ? format(opt) : String(opt)}
        </button>
      ))}
    </span>
  );
}
