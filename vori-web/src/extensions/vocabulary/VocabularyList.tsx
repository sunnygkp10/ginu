/**
 * The Vocabulary entry list (vocabui, task 50) — reusing task 7's shared
 * kit (`ExtensionList`/`ExtensionRow`/`EmptyState`) exactly the way
 * SkillsListScreen does, never a new list or row. The budget-driven
 * excluded/"raise its priority" state lives in `BudgetStrip` beside this,
 * not duplicated onto every row here.
 */
import { AlertTriangle, Languages } from 'lucide-react';
import type { VocabularyEntryRow } from 'vori-types';
import { Tooltip } from '../../components/Tooltip';
import { ExtensionList } from '../shared/ExtensionList';
import { ExtensionRow } from '../shared/ExtensionRow';
import { EmptyState } from '../../components/EmptyState';
import { BRAND } from '../../brand';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons'

function hearSummary(row: VocabularyEntryRow): string {
  const spoken = row.spoken ? `spoken "${row.spoken}"` : 'no spoken form yet';
  const hearCount = row.hear.length;
  const heard = hearCount > 0
    ? `${hearCount} mis-hearing${hearCount === 1 ? '' : 's'} tracked`
    : 'no mis-hearings tracked yet';
  return `${spoken} · ${heard}`;
}

export function VocabularyList({ entries }: { entries: VocabularyEntryRow[] }) {
  return (
    <ExtensionList
      title="Vocabulary"
      isEmpty={entries.length === 0}
      emptyState={
        <EmptyState
          icon={<Languages size={ICON.nav} strokeWidth={1.5} />}
          message="no vocabulary entries yet — a word Ginu's transcriber has never heard, or mishears"
          sayItHint="add Ginu to my vocabulary, spoken jee-noo"
        />
      }
    >
      {entries.map((row) => (
        <ExtensionRow
          key={row.slug}
          name={row.written || row.name}
          useWhen={hearSummary(row)}
          products={row.products}
          modified={row.modified}
          updateAvailable={row.update_available}
          enabled={row.enabled}
          badges={
            <>
              {row.slug === BRAND.wake.word.toLowerCase() && (
                <Tag>
                  worked example
                </Tag>
              )}
              {row.warnings.length > 0 && (
                <Tooltip content={row.warnings.join(' ')}>
                  <Tag tone="status" color="error" className="gap-2xs">
                    <AlertTriangle size={ICON.micro} strokeWidth={1.5} />
                    common word
                  </Tag>
                </Tooltip>
              )}
            </>
          }
        />
      ))}
    </ExtensionList>
  );
}
