import { InlineAlert } from '../../components/InlineAlert';
import { EmptyLine } from '../../components/EmptyState';
import { Presence } from '../../components/Presence';
/**
 * Settings › Data (onboarding design §12.2): the gate's own choices, kept
 * reachable afterward. **Usage reporting** and **Agreement** work end to
 * end — the same `onboarding_reporting` act the gate's switch uses, and
 * the accepted version/date read straight off `session.onboarding.agreement`.
 * **Import context…** (task 3.10) opens the same `Import.tsx` the first run
 * uses, pre-filled from `session.onboarding.scan.roots`, and lists every
 * import this machine has run with a Revert each — counted off
 * `memory.tree`, the same query the Memory screen's own Revert reads.
 * **Profile seeding** is still stubbed: the re-seed door is separate work.
 */

import { ChevronDown, ChevronUp } from 'lucide-react';
import { useState } from 'react';
import { ICON } from '../../components/icons';
import { Button } from '../../components/Button';
import { NotWiredButton } from '../../components/NotWired';
import { Dialog } from '../../components/Dialog';
import { connection } from '../../connection/connection';
import { useServerQuery } from '../../connection/query';
import { EnableToggle } from '../../extensions/shared/EnableToggle';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { Import } from '../onboarding/Import';
import { DISCLOSURE, DocPanel, PRIVACY, TERMS } from '../onboarding/Gate';
import MarkdownView from '../../scratchpad/MarkdownView';
import { useSession, useSettings } from '../../store/slices';
import { useWired } from '../../store/wired';
import { GroupPage, Section } from './shared';

function UsageReportingRow() {
  const reporting = useSettings((s) => s.data.reporting);
  const wired = useWired({ acts: ['onboarding_reporting'] });
  const [note, setNote] = useState('');
  const [showSent, setShowSent] = useState(false);
  const enabled = reporting?.enabled ?? false;

  return (
    <div className="flex flex-col gap-sm">
      <div className="flex items-center justify-between gap-md">
        <span className="text-body font-medium text-fg">Send basic usage reports</span>
        <EnableToggle
          enabled={enabled}
          disabled={!wired.wired}
          label="basic usage reporting"
          onToggle={(next) => {
            setNote('');
            connection.act('onboarding_reporting', { enabled: next }, (ok, why) => {
              if (!ok) setNote(why || 'that could not be changed');
            });
          }}
        />
      </div>
      <p className="text-body text-fg-muted">Off stops new reports at once.</p>
      {DISCLOSURE && (
        <div className="flex flex-col items-start gap-sm">
          <Button variant="ghost" size="compact" aria-expanded={showSent} aria-controls="usage-disclosure"
                  className="inline-flex items-center gap-xs" onClick={() => setShowSent((v) => !v)}>
            What is sent and why
            {showSent ? <ChevronUp size={ICON.inline} strokeWidth={1.5} /> : <ChevronDown size={ICON.inline} strokeWidth={1.5} />}
          </Button>
          <Presence>{showSent && <div id="usage-disclosure" className="doc-prose"><MarkdownView text={DISCLOSURE} /></div>}</Presence>
        </div>
      )}
      <Presence>{note && <InlineAlert tone="error" bare>{note}</InlineAlert>}</Presence>
    </div>
  );
}

function AgreementRow() {
  const agreement = useSession((s) => s.data.onboarding?.agreement);
  const [open, setOpen] = useState(false);
  const accepted = agreement?.accepted_at
    ? new Date(agreement.accepted_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
    : '';

  return (
    <div className="flex flex-col gap-sm">
      <div className="flex flex-wrap items-center justify-between gap-sm">
        <span className="text-body text-fg">
          {agreement?.version
            ? `v${agreement.version}${accepted ? ` · accepted ${accepted}` : ''}`
            : 'not yet accepted'}
        </span>
        <Button variant="secondary" size="compact" onClick={() => setOpen(true)}>Read again</Button>
      </div>
      <Dialog open={open} onClose={() => setOpen(false)} size="lg" ariaLabel="Agreement">
        <div className="flex flex-col gap-xl">
          <DocPanel doc={TERMS} />
          <DocPanel doc={PRIVACY} collapseHeading="Hosted activities" />
        </div>
      </Dialog>
    </div>
  );
}

//: what `source` says about a note Ginu imported from another CLI's files
//: (the same shape the Memory screen's own tree entries carry — see
//: VaultMemory.tsx's `NoteProvenance`).
interface NoteProvenance {
  actor?: string;
  ref?: string;
  tool?: string;
}

interface TreeEntry {
  id: string;
  source?: NoteProvenance | null;
}

function provenance(value: unknown): NoteProvenance | null {
  if (!value || typeof value !== 'object') return null;
  const p = value as NoteProvenance;
  return p.actor === 'import' ? p : null;
}

/** Every import this machine has run (§9.6), newest first, with a Revert
 *  each — the size of what Revert undoes is counted off `memory.tree`,
 *  the list already on screen for the Memory screen's own Revert, rather
 *  than asking the backend a second question it can already answer. */
function PastImports() {
  const imports = useSession((s) => s.data.onboarding?.imports) ?? [];
  const tree = useServerQuery<{ entries: TreeEntry[] }>('memory.tree');
  const revertWired = useWired({ acts: ['onboarding_import_revert'] });
  const [reverting, setReverting] = useState('');

  if (imports.length === 0) {
    return <EmptyLine>Nothing imported yet</EmptyLine>;
  }

  const entries = tree.data?.entries ?? [];
  const revert = (ref: string) => {
    setReverting(ref);
    connection.act('onboarding_import_revert', { ref }, () => setReverting(''));
  };

  return (
    <ul className="flex flex-col gap-sm">
      {[...imports].reverse().map((ref) => {
        const peers = entries.filter((e) => provenance(e.source)?.ref === ref);
        const tool = peers.length ? provenance(peers[0].source)?.tool : '';
        return (
          <li key={ref} className="flex items-center justify-between gap-md rounded-md border border-edge p-sm">
            <span className="text-body text-fg">
              {tool || 'import'} · {peers.length} {peers.length === 1 ? 'note' : 'notes'}
            </span>
            {revertWired.wired ? (
              <Button pending={reverting === ref} variant="ghost" size="compact" disabled={reverting === ref} onClick={() => revert(ref)}>
                {reverting === ref ? 'reverting…' : 'Revert'}
              </Button>
            ) : <NotWiredButton label="Revert" />}
          </li>
        );
      })}
    </ul>
  );
}

/** "Import context…" (§9.6, §12.2): the same `Import.tsx` the first run
 *  uses, in a Modal — it needs no props because it reads its own pre-fill
 *  off `session.onboarding.scan.roots`, whichever door opened it. */
function ImportContextRow() {
  const scanWired = useWired({ acts: ['onboarding_scan'] });
  const [open, setOpen] = useState(false);

  return (
    <div className="flex flex-col gap-md">
      <div className="flex flex-wrap items-center justify-between gap-sm">
        <span className="text-body text-fg-muted">
          Re-scan the folders you named on first run, bring in anything new, or revert an import.
        </span>
        {scanWired.wired ? (
          <Button variant="secondary" size="compact" onClick={() => setOpen(true)}>Import context…</Button>
        ) : (
          <NotWiredButton label="Import context…" />
        )}
      </div>
      <PastImports />
      <Dialog open={open} onClose={() => setOpen(false)} size="md" ariaLabel="Import context">
        <Import />
      </Dialog>
    </div>
  );
}

export function DataGroup() {
  return (
    <GroupPage icon={<InfoIcon surface="settings-data" />}
               description="What Ginu shares, what it agreed to, and what it has imported.">

      <Section title="Usage reporting"><UsageReportingRow /></Section>
      <Section title="Agreement"><AgreementRow /></Section>
      <Section title="Import context…"><ImportContextRow /></Section>
      <Section title="Profile seeding" note="offer it again if skipped — real wiring is separate work">
        <NotWiredButton label="Ask me a few questions by voice" />
      </Section>
    </GroupPage>
  );
}
