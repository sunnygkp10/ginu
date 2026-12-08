import { InlineAlert } from '../../components/InlineAlert';
import { Presence } from '../../components/Presence';
import { useEffect, useRef, useState } from 'react';
import type { WorkProduct, WorkProject } from 'vori-types';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { connection } from '../../connection/connection';
import { markUserGesture } from '../../scratchpad/occupant';
import { useWired } from '../../store/wired';
import { ROW_RULE } from '../../components/Divider';

type Outcome = 'active' | 'complete' | 'cancelled';
const label: Record<Outcome, string> = { active: 'Reopen project', complete: 'Mark complete', cancelled: 'Cancel project' };

export function ProjectActions({ open, onClose, project: p, products, onDelete }: {
  open: boolean; onClose: () => void; project: WorkProject; products: WorkProduct[]; onDelete: () => void;
}) {
  const [page, setPage] = useState<'menu' | 'product' | Outcome>('menu');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const statusWired = useWired({ acts: ['project_status'] });
  const archiveWired = useWired({ acts: ['archive'] });
  const editWired = useWired({ acts: ['project_edit'] });
  const noteWired = useWired({ acts: ['note_edit'] });
  useEffect(() => { if (!open) { setPage('menu'); setError(''); } }, [open]);
  const send = (run: (done: (ok: boolean, why: string) => void) => void) => {
    if (busy.current) return;
    busy.current = true; setPending(true); setError('');
    return new Promise<void>((resolve) => run((ok, why) => {
      resolve();
      busy.current = false; setPending(false);
      if (ok) onClose(); else setError(why || 'The change was refused. Try again.');
    }));
  };
  const archived = p.status === 'archived';
  const item = 'flex w-full items-center gap-lg text-left';
  return <Dialog open={open} onClose={() => { if (!busy.current) onClose(); }} ariaLabel={`${p.name} actions`} size="sm"
    header={<div><p className="text-label text-fg-muted">Project actions</p><h2 className="text-subhead font-semibold text-fg">{p.name}</h2></div>}>
    <div className="work-design flex flex-col gap-xl">
    {page === 'menu' ? <div className="flex flex-col gap-xl">
      <section aria-label="Edit project" className="flex flex-col gap-2xs"><h3 className="mb-2xs text-label text-fg-muted">Edit</h3>
        <Button variant="ghost" className={item} disabled={pending || !noteWired.wired} onClick={() => { markUserGesture(); return send((done) => connection.act('note_edit', { scope: `projects/${p.slug}` }, done)); }}>Edit note</Button>
        <Button variant="ghost" className={item} disabled={pending || !editWired.wired} onClick={() => setPage('product')}>{p.product ? 'Change product' : 'Link to a product'}</Button>
      </section>
      <Presence>{!archived && <section aria-label="Project outcome" className={`flex flex-col gap-2xs pt-lg ${ROW_RULE.above}`}><h3 className="mb-2xs text-label text-fg-muted">Outcome</h3>
        {p.status === 'active' ? <>
          <Button variant="ghost" className={item} disabled={pending || !statusWired.wired} onClick={() => setPage('complete')}>Mark complete<span className="ml-auto text-label text-fg-muted">Finished</span></Button>
          <Button variant="ghost" className={item} disabled={pending || !statusWired.wired} onClick={() => setPage('cancelled')}>Cancel project<span className="ml-auto text-label text-fg-muted">Not pursuing</span></Button>
        </> : <Button variant="ghost" className={item} disabled={pending || !statusWired.wired} onClick={() => setPage('active')}>Reopen project</Button>}
        <Presence>{!statusWired.wired && <p className="text-body text-fg-muted">Lifecycle changes are unavailable on this connection.</p>}</Presence>
      </section>}</Presence>
      <section aria-label="Visibility and removal" className={`flex flex-col gap-2xs pt-lg ${ROW_RULE.above}`}><h3 className="mb-2xs text-label text-fg-muted">Visibility &amp; removal</h3>
        <Button variant="ghost" className={item} disabled={pending || !archiveWired.wired} onClick={() => send((done) => connection.act('archive', { scope: `projects/${p.slug}`, archived: !archived }, done))}>{archived ? `Restore project (${p.archived_from || 'active'})` : 'Archive project'}</Button>
        <p className="px-md text-body text-fg-muted">Hide from view; restore keeps its previous outcome.</p>
        <Button variant="ghost" className={item} disabled={pending} onClick={() => { onClose(); onDelete(); }} style={{ color: 'var(--error)' }}>Delete project…</Button>
      </section>
    </div> : page === 'product' ? <section className="flex flex-col gap-sm" aria-label="Choose product"><h3 className="text-subhead">Choose product</h3>
      <Button variant="ghost" className={item} disabled={pending} onClick={() => send((done) => connection.act('project_edit', { slug: p.slug, product: '' }, done))}>Independent project</Button>
      {products.filter((x) => x.status !== 'archived').map((x) => <Button variant="ghost" className={item} key={x.slug} disabled={pending} onClick={() => send((done) => connection.act('project_edit', { slug: p.slug, product: x.slug }, done))}>{x.name}</Button>)}
      <Button variant="secondary" disabled={pending} onClick={() => setPage('menu')}>Back to actions</Button>
    </section> : <section className="flex flex-col gap-lg" aria-label="Confirm project outcome">
      <h3 className="text-subhead">{label[page]}?</h3>
      <p className="text-body text-fg-muted">{page === 'active' ? 'Return this project to active work. Its files and tasks stay as they are. Nothing starts automatically.' : `${p.tasks.open} unchecked task${p.tasks.open === 1 ? '' : 's'} will stay unchecked. Queued tasks are kept but cannot start until you reopen. Already-running workers may finish and update their own checkboxes. This also clears active voice context.`}</p>
      <Presence>{page !== 'active' && <p className="text-body text-fg-muted">You can reopen this project at any time. Nothing is deleted.</p>}</Presence>
      <div className="flex flex-wrap gap-md"><Button variant="primary" disabled={pending || !statusWired.wired} onClick={() => send((done) => connection.act('project_status', { slug: p.slug, status: page }, done))}>{pending ? 'Saving…' : label[page]}</Button><Button variant="secondary" disabled={pending} onClick={() => setPage('menu')}>Back</Button></div>
    </section>}
    <Presence>{pending && <p role="status" className="text-body text-fg-muted">Saving change…</p>}</Presence>
    <Presence>{error && <InlineAlert tone="error" bare>{error}</InlineAlert>}</Presence>
    </div>
  </Dialog>;
}
