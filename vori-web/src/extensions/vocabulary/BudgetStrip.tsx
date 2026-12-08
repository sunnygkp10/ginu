import { Presence } from '../../components/Presence';
/**
 * The budget-visibility strip (vocabui, task 50) — new because nothing
 * like it exists yet anywhere else in Extensions. Reads `ext.vocab_effective`
 * (task 48 `vocabinbound`'s query, documented shape `{prompt, budget_chars,
 * used_chars, included, dropped}`), which may not be registered on an
 * older server — a silent budget is the exact failure this strip exists
 * to prevent, so when the query isn't there this renders nothing rather
 * than guessing at a shape it was never told (frontend/backend ship
 * independently; never dereference a state field unguarded).
 *
 * `included`/`dropped` are read as loosely as the design's own wording:
 * "vocabulary words in priority order" — a list of the written forms
 * that made it into (or fell out of) the transcriber's `initial_prompt`.
 * `vocabLabel` tolerates either a bare string or an object carrying one,
 * so this never breaks if task 48 ends up shipping richer rows.
 */
import { useState } from 'react';
import { Button } from '../../components/Button';
import { Tooltip } from '../../components/Tooltip';
import { connection } from '../../connection/connection';
import { useServerQuery } from '../../connection/query';
import { useLive } from '../../store/live';
import { useWired } from '../../store/wired';
import type { VocabularyEntryRow } from 'vori-types';
import { Card } from '../../components/Card';
import { ROW_RULE } from '../../components/Divider';

interface VocabEffective {
  prompt: string;
  budget_chars: number;
  used_chars: number;
  included: unknown[];
  dropped: unknown[];
}

function vocabLabel(item: unknown): string {
  if (typeof item === 'string') return item;
  if (item && typeof item === 'object') {
    const o = item as Record<string, unknown>;
    for (const key of ['written', 'slug', 'word', 'name']) {
      if (typeof o[key] === 'string') return o[key] as string;
    }
  }
  return '';
}

function DroppedRow({ entry, label, onRaised }: {
  entry: VocabularyEntryRow | undefined;
  label: string;
  onRaised: () => void;
}) {
  const [raising, setRaising] = useState(false);

  const raise = () => {
    if (!entry) return;
    setRaising(true);
    const next = Math.max(1, (entry.priority ?? 5) - 1);
    connection.command('ext.vocab_edit', { slug: entry.slug, patch: { priority: next } },
      (ok, why) => {
        setRaising(false);
        if (!ok) {
          useLive.getState().toast(`✕ couldn't raise ${label}'s priority${why ? ` — ${why}` : ''}`, true);
        } else {
          useLive.getState().toast(`raised ${label}'s priority — it may take the next utterance to show up`);
          onRaised();
        }
      });
  };

  return (
    <div className={`flex items-center gap-sm py-xs last:after:hidden ${ROW_RULE.below}`}>
      <span className="min-w-0 flex-1 truncate font-mono text-body text-fg-faint">{label}</span>
      <Tooltip content={entry ? '' : 'no matching vocabulary entry found for this word'}>
        <span className="inline-flex">
          <Button pending={raising} variant="secondary" size="compact" disabled={!entry || raising} onClick={raise}>
            {raising ? 'raising…' : 'raise its priority to include it'}
          </Button>
        </span>
      </Tooltip>
    </div>
  );
}

export function BudgetStrip({ entries }: { entries: VocabularyEntryRow[] }) {
  const wired = useWired({ queries: ['ext.vocab_effective'] });
  const query = useServerQuery<VocabEffective>('ext.vocab_effective', {}, { enabled: wired.wired });

  if (!wired.wired) return null;
  if (!query.data) {
    return <p className="text-body text-fg-faint">reading the transcriber's budget…</p>;
  }

  const included = query.data.included.map(vocabLabel).filter(Boolean);
  const dropped = query.data.dropped.map(vocabLabel).filter(Boolean);
  const total = included.length + dropped.length;
  if (total === 0) return null;

  const byWritten = new Map(entries.map((e) => [e.written.trim().toLowerCase(), e]));

  return (
    <Card className="flex flex-col gap-sm">
      <p className="font-mono text-body text-fg">
        {included.length} of {total} word{total === 1 ? '' : 's'} are in the transcriber prompt
        <span className="ml-sm text-label text-fg-faint">
          ({query.data.used_chars} of {query.data.budget_chars} characters)
        </span>
      </p>
      <Presence>{dropped.length > 0 && (
        <div className="flex flex-col">
          {dropped.map((label) => (
            <DroppedRow
              key={label}
              label={label}
              entry={byWritten.get(label.trim().toLowerCase())}
              onRaised={() => query.refetch()}
            />
          ))}
        </div>
      )}</Presence>
    </Card>
  );
}
