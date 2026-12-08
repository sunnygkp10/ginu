/** Permissions: Ginu's mode, what always asks, and the standing exceptions.
 * Everything here is the backend's
 *  answer — the modes, their availability and the serious list come from the
 *  `permissions` slice, never a frontend copy. */
import { InlineAlert } from '../../components/InlineAlert';
import { EmptyLine } from '../../components/EmptyState';
import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import type { PermissionRow } from 'vori-types';
import { connection } from '../../connection/connection';
import { Button } from '../../components/Button';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { NotWired } from '../../components/NotWired';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { usePermissions } from '../../store/slices';
import { useWired } from '../../store/wired';
import { grantWhere } from '../../attention/askOrigin';
import { GroupPage, Section } from './shared';
import { Segmented } from '../../components/Segmented';
import { FILTERS, clock, matches, outcomeWords, type ActivityFilter } from './permissionActivity';
import { MODE_LABELS, modeId } from './permissionModes';
import './permissions.css';
import { Tag } from '../../components/Tag';

/** Mirrors `permissions.GRANTABLE`. The backend is the authority and refuses anything
 *  not on its own table; `ask` marks the classes it turns from a question into silence.
 *  The serious list (push, publish, sudo, delete, history, system) is never grantable. */
const CLASSES: { name: string; what: string; ask?: boolean }[] = [
  { name: 'commit', what: 'git commits in the worktree' },
  { name: 'install', what: 'package installs' },
  { name: 'workspace-write', what: 'file writes inside the workspace' },
  { name: 'shell', what: 'unclassified shell commands in the workspace' },
  { name: 'outside', what: 'touching paths outside the workspace', ask: true },
  { name: 'network', what: 'sending data over the network', ask: true },
];

type Edit = { act: 'perm_revoke_class' | 'perm_revoke_tool' | 'perm_revoke_server' | 'perm_grant_class'; key: string; params: Record<string, unknown> };

function Grants({ title, note, values, tier, origins, revoke, edit, busy }: {
  title: string; note: string; values?: string[]; tier: string; origins?: Record<string, string>;
  revoke: 'perm_revoke_class' | 'perm_revoke_tool' | 'perm_revoke_server'; edit: (e: Edit) => void; busy: string | null;
}) {
  const can = useWired({ acts: [revoke] }).wired;
  const field = revoke === 'perm_revoke_class' ? 'cls' : revoke === 'perm_revoke_tool' ? 'tool' : 'server';
  return (
    <section className="permissions-grants" aria-label={title}>
      <div className="space-y-2xs"><h3 className="text-subhead text-fg">{title}</h3><p className="text-body text-fg-muted">{note}</p></div>
      <div className="space-y-sm">
        {values?.length ? <ul className="permissions-grant-list">{values.map((value, index) => {
          const key = `${revoke}:${value}`;
          return <li className="font-mono text-body text-fg" key={`${value}-${index}`}>{value} <span className="text-fg-faint">· {grantWhere(origins, `${tier}:${value}`)}</span>
            <Button size="compact" variant="ghost" className="ml-sm" aria-label={`Revoke ${value}`} pending={busy === key} disabled={!can || !!busy}
              onClick={() => edit({ act: revoke, key, params: { [field]: value } })}>{busy === key ? 'Revoking…' : 'Revoke'}</Button></li>;
        })}</ul>
          : <p className="text-body text-fg-muted">None reported</p>}
        {!can && <p className="text-body text-fg-muted">This server cannot revoke these grants.</p>}
      </div>
    </section>
  );
}

function ClassGrants({ granted, edit, busy }: { granted: string[]; edit: (e: Edit, done?: () => void) => void; busy: string | null }) {
  const can = useWired({ acts: ['perm_grant_class'] }).wired;
  const [confirm, setConfirm] = useState<string | null>(null);
  const open = CLASSES.filter((c) => !granted.includes(c.name));
  const key = (name: string) => `perm_grant_class:${name}`;
  const grant = (name: string, confirmed: boolean) => edit({ act: 'perm_grant_class', key: key(name), params: confirmed ? { cls: name, confirm: true } : { cls: name } }, () => setConfirm(null));
  const target = CLASSES.find((c) => c.name === confirm);
  return (
    <section className="permissions-grants" aria-label="Grant a class">
      <div className="space-y-2xs"><h3 className="text-subhead text-fg">Grant a class</h3><p className="text-body text-fg-muted">Let a kind of action run without asking.</p></div>
      <div className="space-y-sm">
        <ul className="permissions-grant-list">{open.map((c) => <li className="text-body text-fg" key={c.name}><code className="font-mono">{c.name}</code> <span className="text-fg-muted">· {c.what}</span>
          <Button size="compact" variant={c.ask ? 'danger' : 'secondary'} className="ml-sm" aria-label={`Allow ${c.name}`} pending={busy === key(c.name)} disabled={!can || !!busy}
            onClick={() => (c.ask ? setConfirm(c.name) : grant(c.name, false))}>{busy === key(c.name) ? 'Allowing…' : 'Allow'}</Button></li>)}</ul>
        {!open.length && <p className="text-body text-fg-muted">Every class is already allowed.</p>}
        {!can && <p className="text-body text-fg-muted">This server cannot grant classes from here.</p>}
      </div>
      <ConfirmDialog open={!!target} onClose={() => setConfirm(null)} ariaLabel="Confirm standing grant"
        title={`Allow ${target?.name} without asking?`} variant="danger"
        pending={!!busy} confirmDisabled={!target}
        confirmLabel={busy ? 'Allowing…' : `Allow ${target?.name ?? ''}`}
        onConfirm={() => target && grant(target.name, true)}>
        <p className="text-body text-fg-muted">From now on, {target?.what} runs with no question and no mention, in every session, until you revoke it. This one may not be undoable.</p>
      </ConfirmDialog>
    </section>
  );
}

/** The four modes, widest first as the page lists them. Labels and lines
 *  come from the slice; these are the fallback for an older server. */
const MODE_ORDER = ['full_auto', 'edit', 'ask', 'read_only'] as const;
const RANK: Record<string, number> = { read_only: 0, ask: 1, edit: 2, full_auto: 3 };
const LABELS = MODE_LABELS;
const LINES: Record<string, string> = {
  full_auto: 'Does the work. You only hear about the serious things.',
  edit: 'Edits and runs things in the project. Asks about anything that reaches outside it.',
  ask: 'Checks with you before every change.',
  read_only: 'Looks and answers. Changes nothing.',
};
const ENGINE_NAMES: Record<string, string> = { claude: 'Claude', codex: 'Codex', gemini: 'Gemini', deepseek: 'DeepSeek' };
const SERIOUS_NAMES: Record<string, string> = {
  delete: 'delete outside', history: 'history rewrites', system: 'system changes',
};

/** One confirm per session, and only when loosening to Full auto (§7.2). */
let fullAutoConfirmed = false;
/** Tests reset it; nothing else should. */
export function resetFullAutoConfirm() { fullAutoConfirmed = false; }

function ModePicker() {
  const permissions = usePermissions((s) => s.data);
  const can = useWired({ acts: ['set_permission_mode'] }).wired;
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [switched, setSwitched] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const current = permissions.mode ?? '';
  const engine = permissions.engine ?? '';
  const table = permissions.modes?.[engine];
  const send = (mode: string) => {
    setPending(mode); setError(''); setSwitched(false);
    connection.act('set_permission_mode', { mode }, (ok, why) => {
      setPending(null);
      if (ok) setSwitched(true); else setError(why || 'That mode was refused.');
    });
  };
  const choose = (mode: string) => {
    if (pending || mode === current) return;
    if (mode === 'full_auto' && current in RANK && !fullAutoConfirmed) { setConfirm(true); return; }
    send(mode);
  };
  // A server that cannot switch the mode (an older desktop) is not offered a
  // picker: four choices it would refuse are worse than saying what it runs.
  if (!can) {
    const id = modeId(current);
    return (
      <div className="permissions-modes">
        <p className="text-body text-fg-muted">{id ? `Ginu is running in ${MODE_LABELS[id]}.` : 'This server does not report its mode.'}</p>
        <p className="text-body text-fg-muted">This server cannot switch the mode from here.</p>
      </div>
    );
  }
  const engineName = ENGINE_NAMES[engine] ?? engine;
  const status = !engine ? '' : engine === 'gemini'
    ? `Engine: ${engineName} · runs without Ginu’s gate in Full auto`
    : `Engine: ${engineName} · ${switched ? 'switched' : 'switches instantly'}`;
  return (
    <div className="permissions-modes">
      <div role="radiogroup" aria-label="Ginu’s mode" className="permissions-mode-list">
        {MODE_ORDER.map((mode) => {
          const avail = table?.[mode];
          const off = avail ? !avail.available : false;
          const checked = mode === current;
          const busy = pending === mode;
          return (
            <button key={mode} type="button" role="radio" aria-checked={checked}
              aria-disabled={off || !can || undefined} aria-busy={busy || undefined}
              className={`permissions-mode vori-tap-min ${checked ? 'is-current' : ''} ${off ? 'is-off' : ''}`}
              onClick={() => { if (!off && can) choose(mode); }}>
              <span className="permissions-mode-dot" aria-hidden="true">{busy ? <span className="vori-spinner" /> : null}</span>
              <span className="permissions-mode-text">
                <span className="text-body font-medium text-fg">
                  {permissions.mode_labels?.[mode] ?? LABELS[mode]}
                  {mode === 'full_auto' && <span className="font-normal text-fg-muted"> (default)</span>}
                </span>
                <span className="text-body text-fg-muted">
                  {off ? avail?.reason : permissions.mode_descriptions?.[mode] ?? LINES[mode]}
                </span>
              </span>
            </button>
          );
        })}
      </div>
      {status && <p className="text-body text-fg-faint">{status}</p>}
      {error && <InlineAlert tone="error" bare>{error}</InlineAlert>}
      <ConfirmDialog open={confirm} onClose={() => setConfirm(false)} ariaLabel="Confirm Full auto"
        title="Switch to Full auto?" confirmLabel="Full auto"
        onConfirm={() => { fullAutoConfirmed = true; setConfirm(false); send('full_auto'); }}>
        <p className="text-body text-fg-muted">Full auto: Ginu decides for workers; only pushes, publishing, sudo and deletes outside the project reach you.</p>
      </ConfirmDialog>
    </div>
  );
}

const ACTIVITY_ROWS = 50;

function ActivityRow({ r }: { r: PermissionRow }) {
  const [open, setOpen] = useState(false);
  const who = r.actor === 'main' || r.label === 'main' ? 'Ginu' : r.label || '—';
  return (
    <li className="permissions-activity-row">
      <button type="button" className="permissions-activity-line vori-tap-min" aria-expanded={open}
        onClick={() => setOpen((v) => !v)}>
        <span className="font-mono text-label text-fg-faint">{clock(r.ts)}</span>
        <span className="truncate text-body text-fg">{who}</span>
        <span className="text-body text-fg-muted">{outcomeWords(r.outcome)}</span>
        <span className="truncate text-body text-fg-muted">{r.obj || r.class || ''}</span>
      </button>
      {open && (
        <dl className="permissions-activity-detail text-body">
          {r.obj && <><dt className="text-fg-faint">what</dt><dd className="font-mono text-fg">{r.obj}</dd></>}
          {r.reason && <><dt className="text-fg-faint">reason</dt><dd className="text-fg">{r.reason}</dd></>}
          {r.mode && <><dt className="text-fg-faint">mode</dt><dd className="text-fg">{r.mode}</dd></>}
          {r.verdict && <><dt className="text-fg-faint">verdict</dt><dd className="text-fg">{r.verdict}</dd></>}
          {r.class && <><dt className="text-fg-faint">class</dt><dd className="font-mono text-fg">{r.class}</dd></>}
        </dl>
      )}
    </li>
  );
}

function Activity() {
  const recent = usePermissions((s) => s.data.recent);
  const [params, setParams] = useSearchParams();
  const label = params.get('label') ?? '';
  const [filter, setFilter] = useState<ActivityFilter>(label ? 'Ginu decided' : 'All');
  const rows = [...(recent ?? [])].reverse()
    .filter((r) => (!label || r.label === label) && matches(r, filter))
    .slice(0, ACTIVITY_ROWS);
  return (
    <div className="space-y-sm">
      <div className="flex flex-wrap items-center gap-sm">
        <Segmented options={FILTERS} value={filter} onChange={setFilter} />
        {label && (
          <Button size="compact" variant="ghost" aria-label={`Show every task, not just ${label}`}
            onClick={() => { const next = new URLSearchParams(params); next.delete('label'); setParams(next, { replace: true }); }}>
            {label} ×
          </Button>
        )}
      </div>
      {recent === undefined
        ? <p className="text-body text-fg-muted">This server does not report its decisions.</p>
        : rows.length
          ? <ul className="permissions-activity" aria-label="Activity">{rows.map((r, k) => <ActivityRow key={`${r.ts}-${k}`} r={r} />)}</ul>
          : <EmptyLine>Nothing yet</EmptyLine>}
    </div>
  );
}

export function PermissionsGroup() {
  const { wired } = useWired({ slices: ['permissions'] });
  const permissions = usePermissions((s) => s.data);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState('');
  const edit = (e: Edit, done?: () => void) => {
    if (busy) return;
    setBusy(e.key); setError('');
    connection.act(e.act, e.params as never, (ok, why) => {
      setBusy(null);
      if (ok) done?.(); else { done?.(); setError(why || 'That change was refused.'); }
    });
  };
  const serious = permissions.serious ?? [];
  return (
    <GroupPage icon={<InfoIcon surface="permissions" />} description="Pick how much Ginu does without asking.">
      <div className="permissions-screen">
        {!wired ? <NotWired what="permissions" /> : <>
          <Section title="Ginu"><ModePicker /></Section>
          <Section title="Workers">
            <div className="space-y-2xs">
              <p className="text-body text-fg-muted">Follow your mode, never wider. Roles that only read (diagnose, write-up) stay read-only.</p>
              <Link to="/extensions/agents" className="text-body text-fg underline-offset-2 hover:underline">Set a ceiling per agent →</Link>
            </div>
          </Section>
          {serious.length > 0 && (
            <Section title="Always asks">
              <div className="space-y-sm">
                <ul className="permissions-chips" aria-label="Always asks">
                  {serious.map((c) => <li key={c}><Tag>{SERIOUS_NAMES[c] ?? c}</Tag></li>)}
                </ul>
                <p className="text-body text-fg-muted">These reach you in every mode. They can’t be made automatic.</p>
              </div>
            </Section>
          )}
          <Section title="Activity"><Activity /></Section>
          <Section title="Never ask for…">
            <div className="permissions-standing">
              {error && <InlineAlert tone="error" bare>{error}</InlineAlert>}
              <div className="permissions-grant-sections">
                <Grants title="Standing grants" note="Kinds of action that run without asking." values={permissions.standing_grants} tier="class" origins={permissions.grant_origins} revoke="perm_revoke_class" edit={edit} busy={busy} />
                <ClassGrants granted={permissions.standing_grants ?? []} edit={edit} busy={busy} />
                <Grants title="Servers" note="Every tool from one MCP server." values={permissions.server_grants} tier="server" origins={permissions.grant_origins} revoke="perm_revoke_server" edit={edit} busy={busy} />
                <Grants title="Tools" note="One tool at a time." values={permissions.tool_grants} tier="tool" origins={permissions.grant_origins} revoke="perm_revoke_tool" edit={edit} busy={busy} />
              </div>
            </div>
          </Section>
        </>}
      </div>
    </GroupPage>
  );
}
