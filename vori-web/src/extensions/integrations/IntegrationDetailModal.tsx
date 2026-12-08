import { TextField } from '../../components/Field';
import { Presence } from '../../components/Presence';
/**
 * The integrations detail modal (`integrationui`, task 28) — composed from
 * `ExtensionDetail`'s `variant="modal"` rather than a new dialog or a
 * route: four fields, a status and a credential don't earn a page, the
 * same call the design makes for Triggers.
 *
 * Definition fields come from `ext.read` (task 25's envelope — `mcp` or
 * `probe`/`repair`, whichever `integration_kind` names).
 *
 * **Edit, delete and the enable toggle are live** (B3, `integrationsdoor`):
 * all three go through `integration_verb` → `on_ext`, the same door a
 * spoken `ext integration …` uses, so there is one rulebook and not a
 * screen-side copy of it. Delete is armed before it fires, and it says
 * what it will and will not take: the definition goes, the credential
 * values in the keychain do not.
 *
 * What is still genuinely absent has no query or command on this socket at
 * all — probe verdicts, whether a credential is set, the last probe's tool
 * list, probe/reconnect/export — and those regions keep the app's one "not
 * wired yet" affordance rather than fabricate an answer.
 *
 * Three rules this modal exists to get right, not just render:
 * - **IN-11**: status is a chip plus a "last checked" timestamp, never a
 *   live dot — nothing here polls, so there is never live data to fake one
 *   with anyway.
 * - **IN-12**: a credential value is paste-only. The field below is a plain
 *   controlled `<input>` — nothing in this app fills a form field from the
 *   conversation, so there is no path from a spoken word into it.
 * - **IN-16**: a reconnect can refuse rather than kill a server a live
 *   task's worker depends on. The button says so up front rather than
 *   presenting a future refusal as a plain failure.
 */
import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { useServerQuery } from '../../connection/query';
import { ExtensionDetail } from '../shared/ExtensionDetail';
import { EnableToggle } from '../shared/EnableToggle';
import { ValidationRefusal } from '../shared/ValidationRefusal';
import { Button } from '../../components/Button';
import { NotWired, NotWiredButton } from '../../components/NotWired';
import { Tooltip } from '../../components/Tooltip';
import MarkdownView from '../../scratchpad/MarkdownView';
import { useExtensions } from '../../store/slices';
import { useWired } from '../../store/wired';
import { integrationDelete, integrationEnable } from './integrationVerb';
import type { IntegrationExtensionRow } from './IntegrationsList';
import { Tag } from '../../components/Tag';
import { Card } from '../../components/Card';
import { ROW_RULE } from '../../components/Divider';

interface IntegrationReadResult {
  path: string;
  envelope: Record<string, unknown>;
  body: string;
  content_hash: string;
  modified: boolean | null;
}

type SecretDeclaration = IntegrationExtensionRow['secrets'][number];

function kindLabel(kind: string): string {
  if (kind === 'mcp') return 'MCP';
  if (kind === 'command') return 'command';
  return kind || 'unknown';
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-sm">
      <span className="font-mono text-label font-semibold uppercase text-fg-faint">{title}</span>
      {children}
    </div>
  );
}

function Field({ label, value }: { label: string; value: string }) {
  return (
    <>
      <dt className="text-fg-faint">{label}</dt>
      <dd className="min-w-0 truncate text-fg">{value}</dd>
    </>
  );
}

function DefinitionFields({ kind, envelope }: {
  kind: string;
  envelope: Record<string, unknown> | undefined;
}) {
  if (!envelope) return <NotWired what="extensions · integration definition (ext.read)" />;

  if (kind === 'mcp') {
    const mcp = (envelope.mcp as Record<string, unknown>) || {};
    const args = Array.isArray(mcp.args) ? (mcp.args as string[]) : [];
    return (
      <dl className="grid grid-cols-[auto_1fr] gap-x-md gap-y-2xs font-mono text-body">
        <Field label="transport" value={String(mcp.transport ?? 'stdio')} />
        {mcp.command ? <Field label="command" value={[String(mcp.command), ...args].join(' ')} /> : null}
        {mcp.url ? <Field label="url" value={String(mcp.url)} /> : null}
        <Field label="scope" value={String(mcp.scope ?? 'user')} />
        {mcp.server_name ? <Field label="server name" value={String(mcp.server_name)} /> : null}
      </dl>
    );
  }

  const probe = (envelope.probe as Record<string, unknown>) || {};
  const repair = (envelope.repair as Record<string, unknown>) || {};
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-md gap-y-2xs font-mono text-body">
      <Field label="probe" value={String(probe.run ?? '— none —')} />
      <Field label="repair" value={repair.run ? String(repair.run) : '— none —'} />
    </dl>
  );
}

function CredentialRow({ secret }: { secret: SecretDeclaration }) {
  const [value, setValue] = useState('');
  return (
    <Card className="flex flex-col gap-sm">
      <div className="flex items-center gap-sm">
        <span className="font-mono text-body font-semibold text-fg">{secret.key}</span>
        {secret.required && (
          <Tag>
            required
          </Tag>
        )}
        <span className="flex-1" />
        <Tooltip content="whether a value is set isn't wired to this screen yet (ext integration secret status)">
          <span className="font-mono text-label text-fg-faint">not wired</span>
        </Tooltip>
      </div>
      <Presence>{secret.hint && <p className="text-body text-fg-faint">{secret.hint}</p>}</Presence>
      <div className="flex items-center gap-sm">
        <TextField
          type="password"
          autoComplete="off"
          spellCheck={false}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder="paste a value — never accepted by voice"
          aria-label={`${secret.key} value`}
          className="min-w-0 flex-1"
        />
        <NotWiredButton label="set" />
        <NotWiredButton label="clear" />
      </div>
    </Card>
  );
}

function SourceStrip({ row }: { row: IntegrationExtensionRow }) {
  const source = row.source;
  return (
    <div className="flex flex-wrap items-center gap-x-md gap-y-2xs font-mono text-body text-fg-faint">
      <span>
        {source
          ? `installed from ${source.kind}${source.url ? ` · ${source.url}` : ''}`
          : 'authored here — nothing to compare against'}
      </span>
      <span className="flex items-center gap-xs">
        auto-update: {row.auto_update}
        <NotWiredButton label="check for update" />
      </span>
    </div>
  );
}

export function IntegrationDetailModal({ slug, open, onClose, onEdit }: {
  slug: string | null;
  open: boolean;
  onClose: () => void;
  /** the list swaps this modal for the edit one — see IntegrationsList */
  onEdit?: () => void;
}) {
  const rows = (useExtensions((s) => s.data.integrations) ?? []) as IntegrationExtensionRow[];
  const row = slug ? rows.find((r) => r.slug === slug) : undefined;
  const wired = useWired({ acts: ['integration_verb'] });
  const read = useServerQuery<IntegrationReadResult>(
    'ext.read', { kind: 'integration', slug: slug ?? '' }, { enabled: open && !!slug },
  );
  // Delete is armed, then fired (design §8.4). One click states what goes
  // and what does not; the second is the delete. Re-opening the modal, or
  // opening a different integration, disarms it — an armed destructive
  // button must never be waiting where nobody left it.
  const [armed, setArmed] = useState(false);
  const [why, setWhy] = useState('');
  useEffect(() => { setArmed(false); setWhy(''); }, [open, slug]);

  const runDelete = async () => {
    if (!slug) return;
    if (!armed) { setArmed(true); return; }
    const r = await integrationDelete(slug);
    if (!r.ok) { setWhy(r.message); setArmed(false); return; }
    onClose();
  };

  const toggle = async () => {
    if (!slug || !row) return;
    const r = await integrationEnable(slug, !row.enabled);
    if (!r.ok) setWhy(r.message);
  };

  // A closed modal with nothing ever opened: still mount `ExtensionDetail`
  // so its own presence handling stays in control, just with `open` false.
  if (!row) {
    return <ExtensionDetail variant="modal" open={false} onClose={onClose} name="" />;
  }

  const notes = typeof read.data?.envelope.notes === 'string' ? read.data.envelope.notes : '';

  return (
    <ExtensionDetail
      variant="modal"
      open={open}
      onClose={onClose}
      name={row.name}
      useWhen={row.use_when}
      headerExtra={
        <div className="flex flex-wrap items-center gap-md">
          <span className="flex items-center gap-sm font-mono text-label text-fg-faint">
            {wired.wired ? (
              <EnableToggle enabled={row.enabled} onToggle={toggle} label={row.name} />
            ) : (
              <Tooltip content="not wired to a backend yet">
                <span className="inline-flex">
                  <EnableToggle enabled={row.enabled} onToggle={() => {}} disabled label={row.name} />
                </span>
              </Tooltip>
            )}
            {row.enabled ? 'enabled' : 'paused'}
          </span>
          <Tag>
            {kindLabel(row.integration_kind)}
          </Tag>
        </div>
      }
      sourceStrip={<SourceStrip row={row} />}
    >
      <div className="flex flex-col gap-xl">
        <Section title="definition">
          <DefinitionFields kind={row.integration_kind} envelope={read.data?.envelope} />
        </Section>

        <Section title="status">
          {/* IN-11: a chip plus a timestamp, never a live dot — nothing
              here polls, so there is no live status to render honestly yet */}
          <NotWired what="extensions · integration status — chip + last checked (probe)" />
        </Section>

        <Section title="credentials">
          {row.secrets.length === 0 ? (
            <p className="font-mono text-body text-fg-faint">this integration declares no credentials</p>
          ) : (
            <div className="flex flex-col gap-sm">
              {row.secrets.map((s) => <CredentialRow key={s.key} secret={s} />)}
            </div>
          )}
        </Section>

        <Section title="tools">
          <NotWired what="extensions · integration tools — from the last probe" />
        </Section>

        {notes && (
          <Section title="notes">
            <MarkdownView text={notes} />
          </Section>
        )}

        <ValidationRefusal message={why} />

        <div className={`flex flex-wrap items-center gap-sm pt-md ${ROW_RULE.above}`}>
          {wired.wired && onEdit
            ? <Button size="compact" onClick={onEdit}>edit</Button>
            : <NotWiredButton label="edit" />}
          <NotWiredButton label="probe" />
          <Tooltip content="not wired to a backend yet — a reconnect refuses rather than kill a server a live task's worker depends on">
            <span className="inline-flex cursor-not-allowed">
              <button
                disabled
                className="pointer-events-none cursor-not-allowed rounded-sm border border-line px-md py-xs text-body text-fg-faint"
              >
                reconnect
              </button>
            </span>
          </Tooltip>
          <NotWiredButton label="export" />
          <span className="flex-1" />
          {wired.wired ? (
            <Button variant="danger" size="compact" onClick={runDelete}>
              {armed ? 'really delete' : 'delete'}
            </Button>
          ) : <NotWiredButton label="delete" />}
        </div>
        <Presence>{armed && (
          <p className="text-label text-fg-faint">
            This takes the definition and nothing else. The credential values in your
            keychain stay where they are — clearing one is its own action, because a
            credential taken off this machine cannot be brought back by re-creating a file.
          </p>
        )}</Presence>
      </div>
    </ExtensionDetail>
  );
}
