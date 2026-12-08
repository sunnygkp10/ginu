import { Page } from '../../components/Page';
import { Presence } from '../../components/Presence';
/**
 * `/extensions/vocabulary` (vocabui, task 50) — fills task 8's stub.
 * Not one of the six area tabs (decision 1: vocabulary is a route, not a
 * tab), so it follows `/extensions/settings`'s pattern rather than the
 * `AREAS` self-registration one: its own breadcrumb entry is already
 * hand-listed in `app/crumbs.tsx`, and its info-panel entry is
 * hand-maintained in `infopanel/content.ts` under `extensions-vocabulary`.
 *
 * Three things on one page, per the brief: the entry list (task 7's
 * shared kit, via `VocabularyList`), the `vori` worked example explained
 * inline (read from its own `note` field, never hardcoded, so this stays
 * correct if the seed text changes), and the budget-visibility strip
 * (`BudgetStrip`) — the one genuinely new piece, because nothing like a
 * character-budget readout exists anywhere else in Extensions.
 */
import type { VocabularyEntryRow } from 'vori-types';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { BudgetStrip } from '../../extensions/vocabulary/BudgetStrip';
import { VocabularyList } from '../../extensions/vocabulary/VocabularyList';
import { useExtensions } from '../../store/slices';
import { BRAND } from '../../brand';

function WorkedExample({ row }: { row: VocabularyEntryRow }) {
  return (
    <div className="flex flex-col gap-xs rounded-md border border-dashed border-line p-lg">
      <p className="font-mono text-body text-fg">
        the worked example — <span className="text-fg-muted">every fresh vault ships with one</span>
      </p>
      <p className="text-body text-fg-muted">
        <code className="font-mono text-body text-fg">{row.written}</code> is spoken{' '}
        <code className="font-mono text-body text-fg">&quot;{row.spoken}&quot;</code>
        {row.hear.length > 0 && (
          <> and heard as {row.hear.map((h, i) => (
            <span key={h}>
              {i > 0 && ', '}
              <code className="font-mono text-body text-fg">{h}</code>
            </span>
          ))}</>
        )}
        .
      </p>
      <Presence>{row.note && <p className="text-body text-fg-faint">{row.note}</p>}</Presence>
    </div>
  );
}

export function VocabularyScreen() {
  const entries = (useExtensions((s) => s.data.vocabulary?.entries) ?? []) as VocabularyEntryRow[];
  const workedExample = entries.find((e) => e.slug === BRAND.wake.word.toLowerCase());

  return (
    <Page scroll header={{ info: <InfoIcon surface="extensions-vocabulary" /> }}>

      {workedExample && <WorkedExample row={workedExample} />}

      <BudgetStrip entries={entries} />

      <VocabularyList entries={entries} />
    </Page>
  );
}
