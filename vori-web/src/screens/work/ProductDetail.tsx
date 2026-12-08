import { Presence } from '../../components/Presence';
import { pendingAct } from '../../components/pendingAction';
/** A product's page: what it is, what it owns, how to work on it. It shows only
 *  the product — projects live on the Projects list (design §2). */

import { ArrowUpRight, MoreHorizontal } from 'lucide-react';
import { Button } from '../../components/Button';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import type { WorkProduct, WorkProject } from 'vori-types';
import { ago } from '../../app/format';
import { useViewFacet } from '../../app/viewReport';
import { Dialog } from '../../components/Dialog';
import MarkdownView from '../../scratchpad/MarkdownView';
import { markUserGesture } from '../../scratchpad/occupant';
import { useWired } from '../../store/wired';
import { ArtifactGroups } from './ArtifactGroups';
import { Doc, Prose } from './Doc';
import { LearnedList } from './LearnedList';
import type { Undo } from './WorkScreen';
import { DeleteDialog } from './WorkScreen';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons'

/** the note's own placeholder for a section not yet written
 *  (`_not written yet_`, `vori/work.py:_body`) — checked the same way the
 *  backend checks it (`prod["build_test"].startswith("_")`) rather than
 *  rendering the placeholder markdown itself as if it were real prose. */
function unwritten(text: string): boolean {
  return !text.trim() || text.trim().startsWith('_');
}

/** Where each kind's own detail screen lives (`extensions/areas/*.tsx`) —
 *  every kind's route is `/extensions/<kind>s/:slug`. */
const EXT_AREA_PATH: Record<string, string> = {
  agent: 'agents', skill: 'skills', surface: 'surfaces', workflow: 'workflows',
};

/** the `…` overflow (§4's one rule): everything rarely used moves behind
 *  it, so the title row carries exactly one primary thing — the name. */
function ProductMenu({ p }: { p: WorkProduct }) {
  const [open, setOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const editWired = useWired({ acts: ['note_edit'] });
  const archiveWired = useWired({ acts: ['archive'] });
  const item = 'w-full rounded-sm px-md py-sm text-left text-body text-fg transition hover:bg-raised disabled:cursor-not-allowed disabled:text-fg-faint';
  return (
    <>
      <Button variant="ghost" size="compact" aria-label={`actions for ${p.name}`} onClick={() => setOpen(true)}
              className="work-icon-action">
        <MoreHorizontal size={ICON.nav} />
      </Button>
      <Dialog open={open} onClose={() => setOpen(false)} size="sm" ariaLabel={`actions for ${p.name}`} title={p.name}>
        <div className="work-design flex flex-col gap-3xs">
        <Button variant="ghost" size="compact" disabled={!editWired.wired} className={item}
                onClick={() => { markUserGesture(); return pendingAct('note_edit', { scope: `products/${p.slug}` }, (ok) => { if (ok) setOpen(false); }); }}>
          edit the note ›
        </Button>
        <Button variant="ghost" size="compact" disabled={!archiveWired.wired} className={item}
                onClick={() => { return pendingAct('archive', { scope: `products/${p.slug}`, archived: p.status !== 'archived' }, (ok) => { if (ok) setOpen(false); }); }}>
          {p.status === 'archived' ? 'unarchive' : 'archive'}
        </Button>
        <Button variant="ghost" size="compact" className={item} style={{ color: 'var(--error)' }}
                onClick={() => { setOpen(false); setDeleting(true); }}>
          delete…
        </Button>
        </div>
      </Dialog>
      <DeleteDialog open={deleting} scope={`products/${p.slug}`} name={p.name} onClose={() => setDeleting(false)}
                    what="archive hides it and keeps everything, one click to restore" />
    </>
  );
}

// ── product detail ────────────────────────────────────────────────────

export function ProductDetail({ p, projects, onUndo }: { p: WorkProduct; projects: WorkProject[]; onUndo: (u: Undo) => void }) {
  const navigate = useNavigate();
  const activeProjects = projects.filter((x) => x.product === p.slug && x.status === 'active').length;
  useViewFacet('work', `product ${p.name}`);

  const noteWired = useWired({ acts: ['note_edit'] });
  const editNote = () => { markUserGesture(); return pendingAct('note_edit', { scope: `products/${p.slug}` }); };

  return (
    <Doc>
      <header className="work-product-header">
        <div className="work-eyebrow"><Link to="/work/products">Products</Link><span>/</span><span>{p.name}</span></div>
        <div className="work-title-row"><h1>{p.name}</h1>{p.status === 'archived' && <Tag>Archived</Tag>}<ProductMenu p={p} /></div>
      </header>

      <section aria-label="About">
        <div className="work-section-title"><h2>About</h2><span>Updated {ago(p.updated_at)}</span></div>
        {p.description ? <Prose><MarkdownView text={p.description} /></Prose>
          : <Button variant="ghost" size="compact" disabled={!noteWired.wired} onClick={editNote} className="work-empty-link">Give this product a short description <ArrowUpRight size={ICON.inline} /></Button>}
      </section>

      <ArtifactGroups p={p} onUndo={onUndo} />

      <section className="work-product-reference" aria-label="How to work on it">
        <div className="work-section-title"><h2>How to work on it</h2><Button variant="ghost" size="compact" className="work-text-button" disabled={!noteWired.wired} onClick={editNote}>Edit product note <ArrowUpRight size={ICON.inline} /></Button></div>
        <div className="work-reference-grid">
          <details open={!unwritten(p.build_test)} className="vori-disclosure work-reference-block">
            <summary>Build &amp; test</summary>
            {unwritten(p.build_test) ? <Button variant="ghost" size="compact" disabled={!noteWired.wired} onClick={editNote} className="work-empty-link">Add build and test instructions <ArrowUpRight size={ICON.inline} /></Button>
              : <Prose><MarkdownView text={p.build_test} /></Prose>}
          </details>
          <details open={!unwritten(p.guidelines)} className="vori-disclosure work-reference-block">
            <summary>Guidelines</summary>
            {unwritten(p.guidelines) ? <Button variant="ghost" size="compact" disabled={!noteWired.wired} onClick={editNote} className="work-empty-link">Add guidelines for this product <ArrowUpRight size={ICON.inline} /></Button>
              : <Prose><MarkdownView text={p.guidelines} /></Prose>}
          </details>
        </div>
        <Presence>{(p.extensions ?? []).length > 0 && <div className="work-extension-links"><h3>Connected tools</h3>
          {p.extensions!.map((x) => <Button variant="ghost" size="compact" key={`${x.kind}:${x.slug}`}
            onClick={() => navigate(`/extensions/${EXT_AREA_PATH[x.kind] ?? `${x.kind}s`}/${x.slug}`)}>
            <span>{x.name}</span><span>{x.kind}</span><ArrowUpRight size={ICON.inline} /></Button>)}
        </div>}</Presence>
      </section>

      <LearnedList scope={`products/${p.slug}`} />

      <footer className="work-document-footer">
        <Link to={`/work/projects?product=${encodeURIComponent(p.slug)}`}>See related projects <span className="text-fg-muted">({activeProjects} active)</span> <ArrowUpRight size={ICON.inline} /></Link>
      </footer>
    </Doc>
  );
}
