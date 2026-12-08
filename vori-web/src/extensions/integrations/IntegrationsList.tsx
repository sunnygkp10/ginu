/**
 * `/extensions/integrations` (`integrationui`, task 28; the create/edit/
 * delete door added by B3 `integrationsdoor`). A list (task 7's
 * `ExtensionList`/`ExtensionRow`), a scan strip above it (`ScanStrip`), and
 * a row click opens `IntegrationDetailModal` — a modal, not a page, per the
 * same call the design makes for Triggers: four fields, a status and a
 * credential don't earn a route of their own.
 *
 * `openSlug` is never cleared back to `null` on close — only `modalOpen`
 * flips — so the modal's content stays put while `Modal`'s own exit
 * transition runs (its own doc comment's A1 mistake: a bare `cond &&
 * <Dialog>` unmounts before the exit phase gets to play).
 *
 * This screen owns BOTH modals, detail and edit, rather than nesting one
 * inside the other: two scrims and two escape targets is not a dialog, and
 * "edit" on the detail modal is a swap — close one, open the other.
 * Neither modal saves anything itself; both go through `integrationVerb.ts`
 * to `on_ext`, which is the door a spoken `ext integration …` uses.
 */
import { Page } from '../../components/Page';
import { Plug } from 'lucide-react';
import { useState } from 'react';
import type { ExtensionRow as ExtensionRowData } from 'vori-types';
import { NotWiredButton } from '../../components/NotWired';
import { Button } from '../../components/Button';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { ExtensionList } from '../shared/ExtensionList';
import { ExtensionRow } from '../shared/ExtensionRow';
import { EmptyState } from '../../components/EmptyState';
import { useExtensions } from '../../store/slices';
import { useWired } from '../../store/wired';
import { ScanStrip } from './ScanStrip';
import { IntegrationDetailModal } from './IntegrationDetailModal';
import { IntegrationEditModal } from './IntegrationEditModal';
import { ICON } from '../../components/icons'

/** The area-specific fields `integrations.py`'s `_facade_row` adds on top
 *  of the twelve every extension row carries. */
export interface IntegrationExtensionRow extends ExtensionRowData {
  integration_kind: string;
  secrets: Array<{ key: string; env_var: string; required: boolean; hint: string; ref: string }>;
}

function kindLabel(kind: string): string {
  if (kind === 'mcp') return 'MCP';
  if (kind === 'command') return 'command';
  return kind || 'unknown';
}

function byName(a: ExtensionRowData, b: ExtensionRowData): number {
  return a.name.localeCompare(b.name);
}

export function IntegrationsList() {
  const rows = useExtensions((s) => s.data.integrations) as IntegrationExtensionRow[];
  const sorted = [...rows].sort(byName);
  const wired = useWired({ acts: ['integration_verb'] });
  const [openSlug, setOpenSlug] = useState<string | null>(null);
  const [modalOpen, setModalOpen] = useState(false);
  // `editSlug` null with `editOpen` true is the create — the same modal
  // empty, which is what the design asks for rather than a second form.
  const [editSlug, setEditSlug] = useState<string | null>(null);
  const [editOpen, setEditOpen] = useState(false);

  const openEdit = (slug: string | null) => {
    setModalOpen(false);
    setEditSlug(slug);
    setEditOpen(true);
  };

  return (
    <Page scroll header={{
      info: <InfoIcon surface="extensions-integrations" />,
      actions: wired.wired ? (
        <Button variant="primary" size="compact" onClick={() => openEdit(null)}>New integration</Button>
      ) : <NotWiredButton label="New integration" />,
    }}>

      <ScanStrip />

      <ExtensionList
        isEmpty={sorted.length === 0}
        emptyState={
          <EmptyState
            icon={<Plug size={ICON.nav} strokeWidth={1.5} />}
            message="no integrations yet — an integration is an MCP server or a command your agents can reach. Add one here, or say what you want Ginu to be able to reach."
            sayItHint="“add an integration for my dev account”"
          />
        }
      >
        {sorted.map((row) => (
          <ExtensionRow
            key={row.slug}
            name={row.name}
            useWhen={row.use_when}
            products={row.products}
            modified={row.modified}
            updateAvailable={row.update_available}
            locked={row.system}
            enabled={row.enabled}
            onClick={() => { setOpenSlug(row.slug); setModalOpen(true); }}
            badges={
              <span className="font-mono text-label text-fg-faint">{kindLabel(row.integration_kind)}</span>
            }
          />
        ))}
      </ExtensionList>

      <IntegrationDetailModal
        slug={openSlug}
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        onEdit={() => openSlug && openEdit(openSlug)}
      />

      <IntegrationEditModal
        slug={editSlug}
        open={editOpen}
        onClose={() => setEditOpen(false)}
        onCreated={(slug) => { setOpenSlug(slug); setModalOpen(true); }}
      />
    </Page>
  );
}
