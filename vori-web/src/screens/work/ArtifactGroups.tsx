import { Presence } from '../../components/Presence';
/**
 * Artifacts on the product page (work-surface redesign, Task 6; design §7).
 *
 * Moved out of `WorkScreen.tsx`'s old `ArtifactBoard` and rewritten, not
 * carried over: the fixed row of kind cards plus the one swappable panel
 * below it (10s) is gone. Every kind that has entries is now its own
 * vertical group, stacked in the fixed kind order, all visible at once —
 * no second scroll axis, no card row to keep still.
 *
 * The trade this makes, named in the design doc rather than hidden: an
 * edit or an add reflows the rows below it in the same group, and adding
 * a kind's first artifact reflows every group after it. In exchange, a
 * product with two artifacts no longer carries a permanent 108px strip
 * where four of six cards say "nothing here yet". Two things keep the
 * trade honest: a form always opens where the row was clicked or where
 * "+ add" was clicked, and adding always appends at the group's foot, so
 * nothing above the cursor ever moves.
 */

import { Check, CircleDashed, CircleSlash, Pencil, Plus, Trash2, TriangleAlert, Unplug } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { useContext, useMemo, useRef, useState } from 'react';
import type { ArtifactKind, WorkArtifact, WorkProduct } from 'vori-types';
import { ago } from '../../app/format';
import { connection } from '../../connection/connection';
import { pendingAct } from '../../components/pendingAction';
import { Button } from '../../components/Button';
import { Tooltip } from '../../components/Tooltip';
import { markUserGesture } from '../../scratchpad/occupant';
import { useWired } from '../../store/wired';
import type { Undo } from './WorkScreen';
import { ScratchpadPush, openMarkdown } from './WorkScreen';
import { TextArea, TextField } from '../../components/Field';
import { Count } from '../../components/Tag';
import { ICON } from '../../components/icons'
import { ROW_RULE } from '../../components/Divider';

/** the six built-in kinds, fixed order, always considered even when empty
 *  (D6) — custom kinds follow, in first-seen order among the artifacts
 *  that actually exist. */
const BUILTIN_KINDS: ArtifactKind[] = ['repo', 'package', 'doc', 'pipeline', 'dashboard', 'test-suite'];
const KIND_LABEL: Record<ArtifactKind, string> = {
  repo: 'repositories', package: 'packages', pipeline: 'pipelines', doc: 'docs',
  dashboard: 'dashboards', 'test-suite': 'test suites', custom: 'custom',
};
/** one line of what the dreamer does with each kind — the promise each
 *  kind carries, now the form's hint line and the empty-kind tooltip
 *  rather than a card's own caption (§7). */
const KIND_HINT: Record<ArtifactKind, string> = {
  repo: 'watched — matched to a clone on this machine by remote',
  package: 'named, watched for releases',
  pipeline: 'status readable',
  doc: 'fetched and diffed on change',
  dashboard: 'context only, for now',
  'test-suite': 'context only, for now',
  custom: 'context only — anything else',
};

const iconBtn = 'shrink-0 rounded-sm p-2xs text-fg-muted transition hover:text-fg';
const dangerBtn = 'shrink-0 rounded-sm p-2xs text-fg-muted transition hover:text-error';

function ArtifactForm({ product, kind, customType, existing, onClose }: {
  product: string; kind: ArtifactKind; customType?: string; existing?: WorkArtifact; onClose: () => void;
}) {
  // the kind is fixed by whichever group this form is under, never chosen
  // here — an artifact that belongs under a different kind is deleted and
  // re-added under the right group instead of reassigned in place
  const [identity, setIdentity] = useState(existing?.identity ?? '');
  const [path, setPath] = useState(existing?.path ?? '');
  const [name, setName] = useState(existing?.name ?? '');
  const [url, setUrl] = useState(existing?.url ?? '');
  const [description, setDescription] = useState(existing?.description ?? '');
  const [why, setWhy] = useState('');
  const effectiveCustomType = existing?.custom_type || customType || '';
  const submit = () => {
    const done = (ok: boolean, r: string) => { if (ok) onClose(); else setWhy(r); };
    if (existing) {
      return pendingAct('artifact_edit', {
        product, identity: existing.identity, new_identity: identity.trim(),
        path: path.trim() === (existing.path ?? '') ? null : path.trim(),
        name: name.trim() === (existing.name ?? '') ? null : name.trim(),
        url: url.trim() === (existing.url ?? '') ? null : url.trim(),
        description: description.trim() === (existing.description ?? '') ? null : description.trim(),
      }, done);
    } else {
      return pendingAct('artifact_add', {
        product, kind, identity: identity.trim(), path: path.trim(),
        name: name.trim(), url: url.trim(), description: description.trim(),
        ...(kind === 'custom' ? { custom_type: effectiveCustomType } : {}),
      }, done);
    }
  };
  return (
    <div className="work-create-form work-artifact-form">
      <label>{kind === 'repo' ? 'Repository remote' : kind === 'package' ? 'Package name' : 'Identifier'}
        <TextField autoFocus value={identity} onChange={(e) => setIdentity(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && identity.trim()) submit(); if (e.key === 'Escape') onClose(); }}
          placeholder={kind === 'repo' ? 'https://github.com/team/repository' : 'A unique name or address'} />
      </label>
      <label>Display name <span className="work-field-hint">Optional</span>
        <TextField value={name} onChange={(e) => setName(e.target.value)} placeholder="A readable name" />
      </label>
      <label>Link <span className="work-field-hint">Optional</span>
        <TextField value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" />
      </label>
      <label>Description <span className="work-field-hint">Optional</span>
        <TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={2}
          placeholder="What this artifact is for" />
      </label>
      <label>Local path <span className="work-field-hint">Optional · on this machine</span>
        <TextField value={path} onChange={(e) => setPath(e.target.value)}
          placeholder={kind === 'repo' ? 'Automatically matched by remote' : '/path/to/local/copy'} />
      </label>
      <p className="work-field-hint">{KIND_HINT[kind]}</p>
      {why && <span role="alert" className="text-body" style={{ color: 'var(--error)' }}>{why}</span>}
      <div className="flex items-center gap-sm">
        <Button variant="primary" size="compact" disabled={!identity.trim()} onClick={submit}>{existing ? 'Save' : 'Add'}</Button>
        <Button variant="ghost" size="compact" onClick={onClose}>Cancel</Button>
      </div>
    </div>
  );
}

// ── verification marks (verify brief) ────────────────────────────────
// Three outcomes, worded differently on purpose. `unreachable` must never
// look like `missing`: a private repo the user can't authenticate to from
// here is real, and marking it the same as a typo would teach them to
// ignore the mark, which would make the mark worth nothing. So the words
// carry the difference — "couldn't reach it" is about US, "not there" is
// about the artifact — and only `missing` is allowed a warning colour.
// `not-verifiable` reads neutral: no check exists, nothing is wrong.

const VERIFY_MARK: Record<string, {
  label: string; color: string; retry: string; Icon: LucideIcon;
}> = {
  verified: { label: 'verified', color: 'var(--ok)', retry: '', Icon: Check },
  unreachable: { label: "couldn't reach it", color: 'var(--speaking)', retry: 'try again ›', Icon: Unplug },
  missing: { label: 'not there', color: 'var(--error)', retry: 'check again ›', Icon: TriangleAlert },
  'not-verifiable': { label: 'nothing to check', color: 'var(--fg-faint)', retry: '', Icon: CircleSlash },
  pending: { label: 'not checked yet', color: 'var(--thinking)', retry: 'check ›', Icon: CircleDashed },
};

/** the verification, tolerant of a payload written before it existed —
 *  no record means pending, which is not a failure */
function vOf(a: WorkArtifact) {
  return a.verification ?? { state: 'pending', reason: '', checked_at: 0, checking: false, local: '', flagged: false };
}

function VerifyMark({ product, a }: { product: string; a: WorkArtifact }) {
  const wired = useWired({ acts: ['artifact_verify'] });
  const v = vOf(a);
  const mark = VERIFY_MARK[v.state] ?? VERIFY_MARK.pending;
  const title = [v.reason, v.checked_at ? `checked ${ago(v.checked_at)}` : '',
                 v.local ? `a copy is at ${v.local}` : ''].filter(Boolean).join(' · ');
  return (
    <Tooltip content={title}>
      <span className="flex shrink-0 items-center gap-xs font-mono text-label" style={{ color: mark.color }}>
        <mark.Icon size={ICON.micro} strokeWidth={2.5} />
        {mark.label}
        {(mark.retry || v.checking) && wired.wired && (
          <Button pending={v.checking} variant="ghost" size="compact" onClick={() => pendingAct('artifact_verify', { product, identity: a.identity })}
                  className="underline decoration-dotted underline-offset-2 transition hover:text-fg">
            {mark.retry || 'check ›'}
          </Button>
        )}
      </span>
    </Tooltip>
  );
}

/** One row: mono name/identity, the verify mark, the link, then — wrap,
 *  never bleed (audit finding 8) — the local path or the kind's promise
 *  on a second line below the name whenever the row is too narrow for
 *  one, rather than the old hidden-below-`md` truncation. */
function ArtifactRow({ product, a, fresh, onDelete, onOpen }: {
  product: string; a: WorkArtifact; fresh: boolean; onDelete: () => void; onOpen: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [failed, setFailed] = useState('');
  const editWired = useWired({ acts: ['artifact_edit', 'artifact_delete'] });
  const push = useContext(ScratchpadPush);
  if (editing) return <ArtifactForm product={product} kind={a.kind} existing={a} onClose={() => setEditing(false)} />;
  const open = () => {
    setFailed('');
    if (a.kind !== 'repo') { onOpen(); return; }
    return connection.query<{ text: string; name: string; path: string }>('work.artifact_read', { product, identity: a.identity })
      .then((r) => {
        markUserGesture();
        push(r.name.toLowerCase().endsWith('.md')
          ? { type: 'markdown', title: `${r.name} · ${r.path}`, text: r.text }
          : { type: 'code', title: `${r.name || 'listing'} · ${r.path}`, text: r.text, language: 'text' });
      })
      .catch((e: Error) => setFailed(e.message));
  };
  const secondLine = a.path || (a.kind === 'repo' ? '' : a.promise);
  return (
    <div className={`work-artifact-row flex items-start gap-md ${ROW_RULE.below} py-sm last:after:hidden ${fresh ? 'vori-row-fresh' : ''}`}>
      <div className="flex min-w-0 flex-1 flex-col gap-3xs">
        <div className="flex flex-wrap items-center gap-md">
          <Tooltip content={a.description || 'open in the scratchpad'}>
            <Button variant="ghost" size="compact" onClick={open} className="min-w-0 text-left font-mono text-body text-fg">{a.name || a.identity}</Button>
          </Tooltip>
          {a.name && <span className="font-mono text-body text-fg-faint">{a.identity}</span>}
          <VerifyMark product={product} a={a} />
          {a.url && (
            <a href={a.url} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}
               className="font-mono text-body underline" style={{ color: 'var(--listening)' }}>
              link ›
            </a>
          )}
        </div>
        {failed ? (
          <Button variant="ghost" size="compact" onClick={open} className="text-left font-mono text-body" style={{ color: 'var(--error)' }}>
            {failed.length > 40 ? 'read failed' : failed} · retry ›
          </Button>
        ) : a.kind === 'repo' && !a.path ? (
          <span className="font-mono text-body" style={{ color: 'var(--speaking)' }}>no local path · ask me</span>
        ) : secondLine ? (
          <span className="font-mono text-body text-fg-faint">{secondLine}</span>
        ) : null}
      </div>
      <Button variant="ghost" size="compact" aria-label={`edit ${a.identity}`} disabled={!editWired.wired} onClick={() => setEditing(true)} className={iconBtn}>
        <Pencil size={ICON.inline} strokeWidth={1.5} />
      </Button>
      <Button variant="ghost" size="compact" aria-label={`delete ${a.identity}`} disabled={!editWired.wired} onClick={onDelete} className={dangerBtn}>
        <Trash2 size={ICON.inline} strokeWidth={1.5} />
      </Button>
    </div>
  );
}

/** naming step for a kind of your own (§7): a product-scoped kind, stored
 *  as the existing 'custom' backend kind carrying this name — nothing is
 *  written until the first artifact under it is actually added, so an
 *  abandoned name never touches the note. */
function NameCustomType({ onCancel, onNamed }: { onCancel: () => void; onNamed: (name: string) => void }) {
  const [name, setName] = useState('');
  return (
    <div className="flex max-w-md flex-col gap-sm rounded-md border border-dashed border-line px-lg py-lg">
      <span className="font-mono text-body text-fg-faint">a kind of your own, for this product only</span>
      <TextField autoFocus value={name} onChange={(e) => setName(e.target.value)}
             onKeyDown={(e) => { if (e.key === 'Enter' && name.trim()) onNamed(name.trim()); if (e.key === 'Escape') onCancel(); }}
             placeholder="what do you call it — “vendor”, “runbook”, “model”…" />
      <div className="flex items-center gap-sm">
        <Button variant="primary" size="compact" disabled={!name.trim()} onClick={() => onNamed(name.trim())}>Next</Button>
        <Button variant="ghost" size="compact" onClick={onCancel}>Cancel</Button>
      </div>
    </div>
  );
}

/** the trailing line under the last group (§7): every built-in kind with
 *  nothing declared collapses into one line, with "+ add" opening a kind
 *  picker — the six built-ins still empty, plus a kind of your own. */
function AddArtifactControl({ emptyBuiltins, disabled, onChooseKind, onChooseCustom }: {
  emptyBuiltins: ArtifactKind[]; disabled: boolean;
  onChooseKind: (k: ArtifactKind) => void; onChooseCustom: (name: string) => void;
}) {
  const [picking, setPicking] = useState(false);
  const [naming, setNaming] = useState(false);
  if (naming) {
    return <NameCustomType onCancel={() => setNaming(false)} onNamed={(name) => { onChooseCustom(name); setNaming(false); }} />;
  }
  if (picking) {
    return (
      <div className="flex flex-wrap items-center gap-sm">
        {emptyBuiltins.map((k) => (
          <Button variant="ghost" size="compact" key={k} onClick={() => { onChooseKind(k); setPicking(false); }}
                  className="rounded-sm border border-edge px-sm py-2xs font-mono text-label text-fg-muted transition hover:border-line hover:text-fg">
            {KIND_LABEL[k]}
          </Button>
        ))}
        <Button variant="ghost" size="compact" onClick={() => setNaming(true)}
                className="rounded-sm border border-dashed border-line px-sm py-2xs font-mono text-label text-fg-muted transition hover:border-line hover:text-fg">
          a kind of your own…
        </Button>
        <Button variant="ghost" size="compact" onClick={() => setPicking(false)}>Cancel</Button>
      </div>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-sm font-mono text-body text-fg-faint">
      <Button variant="secondary" disabled={disabled} onClick={() => setPicking(true)}
              className="work-action">
        <Plus size={ICON.control} strokeWidth={1.5} /> Add artifact
      </Button>
    </div>
  );
}

/** one kind, its rows, and its own add-another affordance at the foot —
 *  the fixed unit that stacks vertically in place of the old card. */
function KindGroup({ product, kind, customType, label, rows, freshSet, adding, addWired, onAddAnother, onCloseAdd, onDelete, onOpen }: {
  product: string; kind: ArtifactKind; customType?: string; label: string; rows: WorkArtifact[];
  freshSet: Set<string>; adding: boolean; addWired: boolean;
  onAddAnother: () => void; onCloseAdd: () => void;
  onDelete: (a: WorkArtifact) => void; onOpen: (a: WorkArtifact) => void;
}) {
  return (
    <div className="work-artifact-group">
      <h3 className="work-artifact-kind">{label}<span>{rows.length}</span></h3>
      <div className="flex flex-col">
        {rows.map((a) => (
          <ArtifactRow key={a.identity} product={product} a={a} fresh={freshSet.has(a.identity)}
                       onDelete={() => onDelete(a)} onOpen={() => onOpen(a)} />
        ))}
      </div>
      {adding ? (
        <ArtifactForm product={product} kind={kind} customType={customType} onClose={onCloseAdd} />
      ) : rows.length > 0 && addWired && (
        <Button variant="ghost" size="compact" onClick={onAddAnother} className="work-text-button work-add-another">
          <Plus size={ICON.inline} strokeWidth={1.5} /> Add another
        </Button>
      )}
    </div>
  );
}

/** The one place a product is allowed to raise a flag: an artifact that
 *  WAS verified and has come back missing on two consecutive dreamer
 *  runs. Not a live check — this is what the background pass found, so
 *  opening the page fires nothing at the user's repos. Unreachable artifacts
 *  never appear here; they stay quiet on their own row, because a
 *  network blip or an auth wall is not news and an alarm that cries wolf
 *  is worse than no alarm. First in the artifacts section (§7), unchanged
 *  by this task. */
function RottedFlag({ p }: { p: WorkProduct }) {
  const wired = useWired({ acts: ['artifact_verify'] });
  const gone = p.artifacts.filter((a) => vOf(a).flagged);
  if (gone.length === 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-md gap-y-2xs rounded-md border px-lg py-sm"
         style={{ borderColor: 'var(--error)' }}>
      <span className="font-mono text-label font-semibold uppercase" style={{ color: 'var(--error)' }}>
        {gone.length === 1 ? 'an artifact went missing' : `${gone.length} artifacts went missing`}
      </span>
      <span className="min-w-0 flex-1 text-body text-fg">
        {gone.map((a) => `the ${a.kind} “${a.name || a.identity}”`).join(', ')} — verified before, not there now.
      </span>
      {wired.wired && (
        <Button variant="ghost" size="compact" onClick={() => pendingAct('artifact_verify', { product: p.slug })}
                className="shrink-0 font-mono text-label" style={{ color: 'var(--listening)' }}>
          check them again ›
        </Button>
      )}
    </div>
  );
}

interface Group {
  key: string;
  kind: ArtifactKind;
  customType?: string;
  label: string;
  rows: WorkArtifact[];
}

export function ArtifactGroups({ p, onUndo }: { p: WorkProduct; onUndo: (u: Undo) => void }) {
  const addWired = useWired({ acts: ['artifact_add'] });

  // rows that arrived since the last render flash --listening (voice fill)
  const seen = useRef<Set<string> | null>(null);
  const freshSet = useMemo(() => {
    const now = new Set(p.artifacts.map((a) => a.identity));
    const fresh = new Set<string>();
    if (seen.current) for (const id of now) if (!seen.current.has(id)) fresh.add(id);
    seen.current = now;
    return fresh;
  }, [p.artifacts]);

  // every custom_type actually in use, first-seen order
  const customTypes = useMemo(() => {
    const list: string[] = [];
    for (const a of p.artifacts) {
      if (a.kind !== 'custom') continue;
      const t = a.custom_type || 'custom';
      if (!list.includes(t)) list.push(t);
    }
    return list;
  }, [p.artifacts]);

  // which kind (or which custom type) currently has a form open at its
  // foot — set by a group's own "add another" or by the trailing control
  const [addKind, setAddKind] = useState<ArtifactKind | null>(null);
  const [addCustomType, setAddCustomType] = useState<string | null>(null);

  const groups: Group[] = [
    ...BUILTIN_KINDS.map((k): Group => ({ key: k, kind: k, label: KIND_LABEL[k], rows: p.artifacts.filter((a) => a.kind === k) })),
    ...customTypes.map((t): Group => ({
      key: `custom:${t}`, kind: 'custom', customType: t, label: t,
      rows: p.artifacts.filter((a) => a.kind === 'custom' && (a.custom_type || 'custom') === t),
    })),
  ];
  if (addCustomType && !customTypes.includes(addCustomType)) {
    groups.push({ key: `custom:${addCustomType}`, kind: 'custom', customType: addCustomType, label: addCustomType, rows: [] });
  }

  const openGroupKey = addCustomType ? `custom:${addCustomType}` : addKind;
  const visible = groups.filter((g) => g.rows.length > 0 || g.key === openGroupKey);
  const emptyBuiltins = BUILTIN_KINDS.filter((k) => k !== addKind && !p.artifacts.some((a) => a.kind === k));

  const closeAdd = () => { setAddKind(null); setAddCustomType(null); };

  const del = (a: WorkArtifact) => {
    return pendingAct('artifact_delete', { product: p.slug, identity: a.identity }, (ok) => {
      if (!ok) return;
      onUndo({
        text: `removed ${a.name || a.identity}`,
        redo: () => pendingAct('artifact_add', {
          product: p.slug, kind: a.kind, identity: a.identity, path: a.path,
          name: a.name, url: a.url, description: a.description,
          ...(a.kind === 'custom' ? { custom_type: a.custom_type } : {}),
        }),
      });
    });
  };
  const push = useContext(ScratchpadPush);
  const openOther = (a: WorkArtifact) => {
    const what = a.kind === 'doc' ? 'the fetched copy' : a.kind === 'pipeline' ? 'the live status' : 'its context';
    const label = a.kind === 'custom' ? a.custom_type : a.kind;
    openMarkdown(push, a.name || a.identity, `**${label}** · ${a.identity}\n\n${a.description ? `${a.description}\n\n` : ''}${what} lands here when the dreamer's side of this product is built — this kind's promise is *${KIND_HINT[a.kind]}*.`);
  };

  return (
    <section className="work-artifacts" aria-label="Repositories and resources">
      <div className="work-section-title"><h2>Repositories &amp; resources <Count className="ml-sm">{p.artifacts.length}</Count></h2></div>
      <AddArtifactControl emptyBuiltins={emptyBuiltins} disabled={!addWired.wired}
                           onChooseKind={(k) => setAddKind(k)} onChooseCustom={(name) => setAddCustomType(name)} />
      <RottedFlag p={p} />
      <Presence>{p.artifacts.length === 0 && <p className="work-artifact-empty">The repositories, packages, docs and tools this product owns. Add the first artifact to keep it in view.</p>}</Presence>
      <div className="flex flex-col gap-lg">
        {visible.map((g) => (
          <KindGroup key={g.key} product={p.slug} kind={g.kind} customType={g.customType} label={g.label}
                     rows={g.rows} freshSet={freshSet} addWired={addWired.wired}
                     adding={g.key === openGroupKey}
                     onAddAnother={() => (g.kind === 'custom' ? setAddCustomType(g.customType ?? '') : setAddKind(g.kind))}
                     onCloseAdd={closeAdd}
                     onDelete={del} onOpen={openOther} />
        ))}
      </div>
    </section>
  );
}
