/** One stage file as its own page (design §6): read it, Edit and save, Accept,
 *  Reopen, Delete. A review lease on the same file turns Edit and Accept off so
 *  the page and the scratchpad never fight over it. */
import { MoreHorizontal } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import type { StageName, WorkProject } from 'vori-types';
import { ago } from '../../app/format';
import { useViewFacet } from '../../app/viewReport';
import { connection } from '../../connection/connection';
import { Button } from '../../components/Button';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { TextArea } from '../../components/Field';
import { InlineAlert } from '../../components/InlineAlert';
import { Dialog } from '../../components/Dialog';
import { pendingAct } from '../../components/pendingAction';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons';
import MarkdownView from '../../scratchpad/MarkdownView';
import { useReview } from '../../store/slices';
import { useWired } from '../../store/wired';
import { Doc, Prose } from './Doc';
import { STAGES, STAGE_NAME } from './projectFocus';
import { useUnsavedGuard } from './useUnsavedGuard';

interface FileRead { content: string; content_hash: string; updated_at: number }

/** The design file's `## Assumptions` section, pulled to the top (it is the
 *  checkable part). Returns it and the file without it. */
export function splitAssumptions(text: string): { assumptions: string; rest: string } {
  const lines = text.split('\n');
  const start = lines.findIndex((l) => /^##\s+assumptions\s*$/i.test(l.trim()));
  if (start < 0) return { assumptions: '', rest: text };
  let end = lines.findIndex((l, i) => i > start && /^#{1,2}\s/.test(l));
  if (end < 0) end = lines.length;
  return { assumptions: lines.slice(start, end).join('\n').trim(), rest: [...lines.slice(0, start), ...lines.slice(end)].join('\n').trim() };
}

export function StageFilePage({ p, stage }: { p: WorkProject; stage: StageName }) {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const st = p.stages[stage];
  const review = useReview((s) => s.data.active);
  const leased = String(review?.agent ?? '') === `vori:projects/${p.slug}/${stage}.md`;
  const writeWired = useWired({ acts: ['section_write'] });
  const [file, setFile] = useState<FileRead | null>(null);
  const [loadError, setLoadError] = useState('');
  const [editing, setEditing] = useState(false);
  const [buffer, setBuffer] = useState('');
  const [conflict, setConflict] = useState(false);
  const [problem, setProblem] = useState('');
  const [confirmAccept, setConfirmAccept] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [menu, setMenu] = useState(false);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const [why, setWhy] = useState('');
  useViewFacet('work', `project ${p.name} ${stage} file`);

  const load = useCallback(() => {
    setLoadError('');
    return connection.query<FileRead>('work.read', { scope: `projects/${p.slug}`, file: `${stage}.md` })
      .then(setFile).catch((e: Error) => setLoadError(e.message || 'Could not read the file.'));
  }, [p.slug, stage]);
  // re-read when the file changes under us (an accept, a voice edit) — never mid-edit
  useEffect(() => { if (!editing) void load(); }, [load, st?.updated_at, st?.state]);

  const dirty = editing && file !== null && buffer !== file.content;
  const guard = useUnsavedGuard(dirty);

  const startEdit = useCallback(() => { if (file) { setBuffer(file.content); setConflict(false); setProblem(''); setEditing(true); } }, [file]);
  // arriving from "Add a stage file" opens straight in the editor
  useEffect(() => {
    if (params.get('edit') && file && !editing && !leased) {
      startEdit();
      const next = new URLSearchParams(params); next.delete('edit'); setParams(next, { replace: true });
    }
  }, [params, file, editing, leased, startEdit, setParams]);

  const save = () => pendingAct('section_write', { scope: `projects/${p.slug}`, file: `${stage}.md`, content: buffer, expected_hash: file?.content_hash ?? '' }, (ok, r) => {
    if (!ok) { if (/conflict/i.test(r)) setConflict(true); else setProblem(r); return; }
    setEditing(false); setConflict(false); setProblem('');
    void load();
  });
  const discard = () => { setEditing(false); setConflict(false); setProblem(''); };
  const reload = () => { setEditing(false); setConflict(false); void load(); };

  const accept = (accepted: boolean) => pendingAct('stage_accept', { project: p.slug, stage, accepted }, (ok, r) => {
    if (!ok) { setWhy(r); return; }
    setWhy(''); setConfirmAccept(false);
  });
  const remove = () => pendingAct('stage_delete', { project: p.slug, stage }, (ok, r) => {
    if (!ok) { setWhy(r); return; }
    navigate(`/work/projects/${p.slug}`, { replace: true });
  });
  const addNext = (next: StageName) => pendingAct('stage_create', { project: p.slug, stage: next }, (ok, r) => {
    if (!ok) { setWhy(r); return; }
    navigate(`/work/projects/${p.slug}/files/${next}?edit=1`);
  });

  if (!st?.exists) {
    return <Doc><p role="status" className="text-body text-fg-muted">{p.name} has no {stage} file. <Link className="underline" to={`/work/projects/${p.slug}`}>Back to the project</Link></p></Doc>;
  }
  const accepted = st.state === 'accepted';
  const drafted = st.state === 'drafted';
  const closed = p.status !== 'active';
  const next = STAGES[STAGES.indexOf(stage) + 1];
  const nextMissing = next && !p.stages[next]?.exists ? next : undefined;
  const parts = file && stage === 'design' ? splitAssumptions(file.content) : { assumptions: '', rest: file?.content ?? '' };
  const acceptCopy = stage === 'tasks'
    ? `Accepting tasks puts ${p.tasks.open} open task${p.tasks.open === 1 ? '' : 's'} on the board.`
    : `Mark ${STAGE_NAME[stage].toLowerCase()} as accepted. You can reopen it later.`;

  return (
    <Doc>
      <header className="work-project-header">
        <div className="work-eyebrow">
          <Link to="/work/projects">Projects</Link><span>/</span>
          <Link to={`/work/projects/${p.slug}`}>{p.name}</Link><span>/</span><span>{STAGE_NAME[stage]}</span>
        </div>
        <div className="work-title-row">
          <h1>{STAGE_NAME[stage]}</h1>
          <Tag tone={accepted ? 'status' : 'neutral'} color={accepted ? 'ok' : undefined}>{leased ? 'In review' : accepted ? 'Accepted' : 'In progress'}</Tag>
          <Button variant="ghost" size="compact" aria-label={`${STAGE_NAME[stage]} actions`} onClick={() => setMenu(true)} className="work-icon-action">
            <MoreHorizontal size={ICON.nav} strokeWidth={1.5} />
          </Button>
        </div>
        <div className="work-project-meta"><span>Updated {ago(st.updated_at)}</span></div>
      </header>

      {leased && (
        <InlineAlert tone="info" className="items-center">
          In review in the scratchpad. Finish there first — Edit and Accept are off until it is closed.
        </InlineAlert>
      )}

      <div className="flex flex-wrap items-center gap-sm" role="toolbar" aria-label="File actions">
        {!editing && <Button variant="secondary" size="compact" disabled={leased || !file || !writeWired.wired} onClick={startEdit}>Edit</Button>}
        {editing && <>
          <Button variant="primary" size="compact" disabled={!dirty || conflict} onClick={save}>Save</Button>
          <Button variant="ghost" size="compact" onClick={() => { if (dirty) setConfirmDiscard(true); else discard(); }}>Discard</Button>
        </>}
        {!editing && drafted && <Button variant="primary" size="compact" disabled={leased || closed} onClick={() => { setWhy(''); setConfirmAccept(true); }}>Accept</Button>}
        {!editing && accepted && <Button variant="ghost" size="compact" disabled={leased || closed} onClick={() => accept(false)}>Reopen</Button>}
        <Button variant="ghost" size="compact" onClick={() => guard.guard(`/work/projects/${p.slug}`)}>Back to project</Button>
      </div>
      {why && !confirmAccept && !confirmDelete && <span role="alert" className="text-body text-error">{why}</span>}

      {stage === 'tasks' && (
        <p className="text-body text-fg-muted">Tasks are managed on the <Link className="underline" to={`/work/projects/${p.slug}`}>project page</Link>.</p>
      )}
      {conflict && (
        <InlineAlert tone="error" className="items-center" action={<Button variant="secondary" size="compact" onClick={reload}>Reload</Button>}>
          This file changed since you opened it. Reload to see the latest; your edit is not saved.
        </InlineAlert>
      )}
      {problem && <span role="alert" className="text-body text-error">{problem}</span>}
      {loadError && <InlineAlert tone="error" className="items-center" action={<Button variant="secondary" size="compact" onClick={() => void load()}>Retry</Button>}>{loadError}</InlineAlert>}

      {editing ? (
        <TextArea aria-label={`${STAGE_NAME[stage]} text`} mono value={buffer} onChange={(e) => setBuffer(e.target.value)} rows={24} spellCheck={false} />
      ) : file && (
        <>
          {parts.assumptions && <section aria-label="Assumptions" className="rounded-md border border-edge p-lg"><Prose><MarkdownView text={parts.assumptions} /></Prose></section>}
          <Prose><MarkdownView text={parts.rest} /></Prose>
        </>
      )}

      {accepted && nextMissing && !editing && !closed && (
        <p className="text-body text-fg-muted">
          Next, if it helps: <Button variant="ghost" size="compact" className="underline" onClick={() => addNext(nextMissing)}>Add {STAGE_NAME[nextMissing]}</Button>
        </p>
      )}

      <Dialog open={menu} onClose={() => setMenu(false)} size="sm" ariaLabel={`${STAGE_NAME[stage]} actions`}
              title={`${STAGE_NAME[stage]} actions`}>
        <div className="work-design flex flex-col gap-3xs">
        <Button variant="ghost" size="compact" style={{ color: 'var(--error)' }} disabled={leased}
                className="w-full rounded-sm px-md py-sm text-left text-body transition hover:bg-raised disabled:cursor-not-allowed"
                onClick={() => { setMenu(false); setWhy(''); setConfirmDelete(true); }}>Delete file…</Button>
        </div>
      </Dialog>
      <ConfirmDialog open={confirmAccept} onClose={() => setConfirmAccept(false)} title={`Accept ${STAGE_NAME[stage].toLowerCase()}?`}
                     confirmLabel="Accept" onConfirm={() => accept(true)}>
        <p className="text-body text-fg-muted">{acceptCopy}</p>
        {why && <span role="alert" className="text-body text-error">{why}</span>}
      </ConfirmDialog>
      <ConfirmDialog open={confirmDelete} onClose={() => setConfirmDelete(false)} title={`Delete ${STAGE_NAME[stage].toLowerCase()}?`}
                     variant="danger" confirmLabel="Delete" onConfirm={remove}>
        <p className="text-body text-fg-muted">This removes {stage}.md as one vault commit; the vault is git, so it can be reverted from history.</p>
        {why && <span role="alert" className="text-body text-error">{why}</span>}
      </ConfirmDialog>
      <ConfirmDialog open={confirmDiscard} onClose={() => setConfirmDiscard(false)} title="Discard your changes?" cancelLabel="Keep editing"
                     variant="danger" confirmLabel="Discard" onConfirm={() => { setConfirmDiscard(false); discard(); }}>
        <p className="text-body text-fg-muted">Your edits to {stage}.md are not saved.</p>
      </ConfirmDialog>
      <ConfirmDialog open={guard.pending} onClose={guard.stay} title="Leave without saving?" cancelLabel="Keep editing"
                     variant="danger" confirmLabel="Leave" onConfirm={guard.leave}>
        <p className="text-body text-fg-muted">Your edits to {stage}.md are not saved.</p>
      </ConfirmDialog>
    </Doc>
  );
}
