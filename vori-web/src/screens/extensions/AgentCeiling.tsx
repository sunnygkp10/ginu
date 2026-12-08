/** Agents › <agent> › Permissions ceiling (permission modes §3.2): the widest
 *  mode one of your agents may run under — never wider than yours. Ginu's
 *  own team is fixed: read-only roles stay read-only, the rest follow you. */
import { InlineAlert } from '../../components/InlineAlert';
import { useState } from 'react';
import { connection } from '../../connection/connection';
import { useWired } from '../../store/wired';
import type { RadioOption } from '../../extensions/shared/RadioGroup';
import '../settings/permissions.css';

type Ceiling = 'full_auto' | 'edit' | 'ask' | 'read_only';

const MODES = [
  ['full_auto', 'Full auto', 'Follows your mode, whatever it is.'],
  ['edit', 'Edit automatically', 'At most edits and commands in the project.'],
  ['ask', 'Ask', 'At most asks before every change.'],
  ['read_only', 'Read only', 'Never changes anything.'],
] as const;

export function defaultCeiling(mandate: string): Ceiling {
  return mandate === 'read_only' ? 'read_only' : 'full_auto';
}

/** The same four rows for the builder's RadioGroup, the mandate's default
 *  marked. The builder stores "" for the default so it follows a mandate
 *  change, exactly as the stored field does. */
export function ceilingOptions(mandate: string): RadioOption<Ceiling>[] {
  const fallback = defaultCeiling(mandate);
  return MODES.map(([value, label, note]) => ({
    value, note, label: value === fallback ? `${label} (default)` : label,
  }));
}

export function AgentCeiling({ slug, mandate, ceiling, system }: {
  slug: string; mandate: string; ceiling?: string; system?: boolean;
}) {
  const can = useWired({ acts: ['set_agent_ceiling'] }).wired;
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState('');
  const fallback = defaultCeiling(mandate);
  const current = ceiling || fallback;
  if (system) {
    return (
      <div className="flex flex-col gap-2xs">
        <span className="font-mono text-label font-semibold uppercase text-fg-faint">permissions ceiling</span>
        <p className="text-body text-fg-muted">
          {MODES.find((m) => m[0] === fallback)?.[1]} — fixed for Ginu’s own agents: read-only roles stay read-only, the rest follow your mode.
        </p>
      </div>
    );
  }
  const choose = (mode: string) => {
    if (pending || mode === current || !can) return;
    setPending(mode); setError('');
    connection.act('set_agent_ceiling', { slug, ceiling: mode === fallback ? '' : mode }, (ok, why) => {
      setPending(null);
      if (!ok) setError(why || 'That ceiling was refused.');
    });
  };
  return (
    <div className="flex flex-col gap-sm">
      <span className="font-mono text-label font-semibold uppercase text-fg-faint">permissions ceiling</span>
      <div role="radiogroup" aria-label="Permissions ceiling" className="permissions-mode-list">
        {MODES.map(([id, label, line]) => (
          <button key={id} type="button" role="radio" aria-checked={id === current}
            aria-disabled={!can || undefined} aria-busy={pending === id || undefined}
            className={`permissions-mode vori-tap-min ${id === current ? 'is-current' : ''}`}
            onClick={() => choose(id)}>
            <span className="permissions-mode-dot" aria-hidden="true">{pending === id ? <span className="vori-spinner" /> : null}</span>
            <span className="permissions-mode-text">
              <span className="text-body font-medium text-fg">
                {label}{id === fallback && <span className="font-normal text-fg-muted"> (default)</span>}
              </span>
              <span className="text-body text-fg-muted">{line}</span>
            </span>
          </button>
        ))}
      </div>
      <p className="text-body text-fg-faint">Never wider than your own mode.</p>
      {!can && <p className="text-body text-fg-muted">This server cannot set a ceiling from here.</p>}
      {error && <InlineAlert tone="error" bare>{error}</InlineAlert>}
    </div>
  );
}
