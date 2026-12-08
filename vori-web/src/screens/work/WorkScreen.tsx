import { InlineAlert } from '../../components/InlineAlert';
import { TextArea, TextField } from '../../components/Field';
import { Skeleton } from '../../components/SurfaceSkeleton';
import { pendingAct } from '../../components/pendingAction';
/**
 * Work: routing plus the chrome shared by the product and project pages
 * (work-surface redesign, Task 3, supersedes 10s's shelf-based layout, D1–D18).
 *
 * The shelf is gone — `WorkNav.tsx` (Task 1) is the only way to move
 * between products and projects now, nested in the secondary-nav column
 * the way `ShellNav` nests Shell's items. This file just resolves
 * `/work/:child/:slug` to a selected product or project and renders its
 * page (`ProductDetail.tsx` / `ProjectDetail.tsx`, each its own file as
 * of this task), plus the pieces both pages and both empty states share:
 * the delete dialog, the two create forms, the scratchpad push context,
 * the 6s undo toast, and the loading/error/empty states.
 *
 * Everything about what's ON a product or project page moved to those
 * two files unchanged — this task is the frame, not the content. Tasks 4
 * and 6 redesign the pages themselves.
 */

import { Archive, Plus } from 'lucide-react';
import { createContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useAction } from '../../keys/useAction';
import { Navigate, useNavigate, useParams } from 'react-router-dom';
import type { Component, StageName } from 'vori-types';
import { connection } from '../../connection/connection';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { ActionToast } from '../../components/Toasts';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { markUserGesture, useLocalScratchpadOwner } from '../../scratchpad/occupant';
import { Sheet } from '../../components/Sheet';
import { ScratchpadColumn, ScratchpadSheet, useScratchpadPanel } from '../../scratchpad/panel';
import { useLive } from '../../store/live';
import { useProjects } from '../../store/slices';
import { useWired } from '../../store/wired';
import { ProductDetail } from './ProductDetail';
import { ProjectDetail } from './ProjectDetail';
import { ProductsList } from './ProductsList';
import { ProjectsList } from './ProjectsList';
import { StageFilePage } from './StageFilePage';
import { STAGES } from './projectFocus';
import { ProjectCreateDialog } from './ProjectCreateDialog';
import { ICON } from '../../components/icons'


// ── opening things in the scratchpad (part 4) ─────────────────────────
//
// This page hosts the SAME scratchpad shell as Home, but its content is
// Work's own — local to this page, discarded on navigation, never
// written into Home's global pad (padstate rule 2). WorkScreen creates
// its own owner (useLocalScratchpadOwner) and hands the push it holds
// down through this context, so a click three components deep can reach
// it without threading a prop through everything in between.

export const ScratchpadPush = createContext<(obj: Component) => void>(() => {});

export function openMarkdown(push: (obj: Component) => void, title: string, text: string) {
  markUserGesture();
  push({ type: 'markdown', title, text });
}

function DetailSkeleton() {
  return (
    <div role="status" aria-label="Loading work" className="flex max-w-2xl flex-col gap-md pt-lg">
      <Skeleton className="h-5 w-1/3" />
      <Skeleton className="h-3 w-3/4" />
      <Skeleton className="h-3 w-1/2" />
      {[0, 1, 2].map((i) => <Skeleton key={i} className="h-9 w-full" />)}
    </div>
  );
}

function NoSelection({ kind, slug, onCreate }: { kind: string; slug?: string; onCreate: () => void }) {
  return <div className="flex max-w-prose flex-col items-start gap-md py-2xl">
    <h1 className="text-heading text-fg">{slug ? `${kind} unavailable` : `No active ${kind.toLowerCase()}s`}</h1>
    <p className="text-body text-fg-muted">{slug
      ? `This link no longer resolves to a ${kind.toLowerCase()}. Choose another from the list.`
      : `Nothing here is active. You can create a ${kind.toLowerCase()}.`}</p>
    {!slug && <Button onClick={onCreate}>New {kind.toLowerCase()}</Button>}
  </div>;
}

/** ERROR (10q): --error + a plain retry, never accent, never a toast */
function ErrorBlock({ what, onRetry }: { what: string; onRetry: () => void }) {
  return (
    <InlineAlert tone="error" className="max-w-xl items-center" action={<Button variant="secondary" size="compact" onClick={onRetry}>retry</Button>}>
      {what}
    </InlineAlert>
  );
}

/** EMPTY (10q): dashed, one plain instruction, both roads */
function EmptyBlock({ title, say, onCreate, what }: { title: string; say: string; onCreate: () => void; what: string }) {
  return (
    <div className="flex max-w-xl flex-col items-center gap-sm rounded-md border border-dashed border-line px-2xl py-2xl text-center">
      <Button variant="ghost" size="compact" aria-label={`new — ${title}`} onClick={onCreate} className="text-fg-muted transition hover:text-fg"><Plus size={ICON.control} strokeWidth={1.5} /></Button>
      <span className="text-subhead font-semibold text-fg">{title}</span>
      <span className="max-w-md text-body text-fg-muted">{what} Say <span className="text-fg">“{say}”</span> and Ginu writes the note for you to correct. Or press <Button variant="ghost" size="compact" onClick={onCreate} className="underline" style={{ color: 'var(--listening)' }}>+</Button> to write it yourself.</span>
    </div>
  );
}

// ── the 6s undo toast for row deletes (10q) ───────────────────────────

export interface Undo { text: string; redo: () => void }

/** `open` is a prop rather than a mount gate — the caller renders this
 *  unconditionally now, the same fix A1 needed on the scratchpad: a bare
 *  `cond && <DeleteDialog>` unmounts before the exit phase (audit A8) ever
 *  gets to run. `scope`/`name`/`what` stay valid across a close since
 *  they're derived from the still-mounted product/project, so — unlike
 *  the task detail popup — there's no last-known-value to remember here. */
export function DeleteDialog({ open, scope, name, what, onClose }: {
  open: boolean; scope: string; name: string; what: string; onClose: () => void;
}) {
  const navigate = useNavigate();
  const [preview, setPreview] = useState<{ files: number; stage_files: number; learned: number; board_open: number } | null>(null);
  const [why, setWhy] = useState('');
  useEffect(() => {
    if (!open) return;
    setPreview(null);
    connection.query<{ files: number; stage_files: number; learned: number; board_open: number }>('work.delete_preview', { scope })
      .then(setPreview).catch(() => setPreview({ files: 1, stage_files: 0, learned: 0, board_open: 0 }));
  }, [open, scope]);
  useAction('overlay.close', () => onClose(), { enabled: open });
  const isProject = scope.startsWith('projects/');
  const goes = preview ? [
    isProject ? 'the project note' : 'the product note',
    isProject && preview.stage_files ? `${preview.stage_files === 4 ? 'all four' : preview.stage_files} stage file${preview.stage_files === 1 ? '' : 's'}` : '',
    !isProject && preview.files > 1 ? `${preview.files - 1} note${preview.files === 2 ? '' : 's'} at its scope` : '',
    preview.learned ? `${preview.learned} learned entr${preview.learned === 1 ? 'y' : 'ies'} at its scope` : '',
  ].filter(Boolean).join(', ') : '…';
  return (
    <Dialog open={open} onClose={onClose} size="sm" ariaLabel={`delete ${name}`}
            title={<>Delete “{name}”?</>}
            footer={<>
              <Button variant="secondary" size="compact" onClick={() => { return pendingAct('archive', { scope, archived: true }, (ok, r) => { if (ok) onClose(); else setWhy(r); });
              }}>
                <Archive size={ICON.micro} strokeWidth={1.5} /> Archive instead
              </Button>
              <Button variant="ghost" size="compact" onClick={onClose}>Cancel</Button>
              <span className="flex-1" />
              <Button variant="danger" size="compact" onClick={() => { return pendingAct('delete', { scope }, (ok, r) => {
                  if (!ok) { setWhy(r); return; }
                  onClose();
                  navigate(isProject ? '/work/projects' : '/work/products', { replace: true });
                });
              }}>
                Delete
              </Button>
            </>}>
      <p className="text-body text-fg-muted">
        This deletes {goes}.
        {isProject && preview && preview.board_open > 0 && ` Its ${preview.board_open} open board task${preview.board_open === 1 ? '' : 's'} lose${preview.board_open === 1 ? 's' : ''} the project label but stay${preview.board_open === 1 ? 's' : ''} on the board.`}
        {!isProject && ' Projects inside it become standalone and keep everything of their own.'}
      </p>
      <p className="font-mono text-body text-fg-faint">the vault is git — this lands as one commit and can be reverted from history</p>
      {why && <span className="font-mono text-body" style={{ color: 'var(--error)' }}>{why}</span>}
      <span className="font-mono text-body text-fg-faint">{what}</span>
    </Dialog>
  );
}

// ── the create forms (name + description only, 10q) ──────────────────

export function ProductCreate({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [why, setWhy] = useState('');
  const submit = () => pendingAct('product_create', { name: name.trim(), description: description.trim() }, (ok, r, data) => {
    if (!ok) { setWhy(r); return; }
    onClose();
    const slug = (data as { result?: string } | undefined)?.result;
    if (slug) navigate(`/work/products/${slug}`);
  });
  return (
    <div className="work-create-form vori-content-enter">
      <label>Product name<TextField autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="What your team calls it"
             onKeyDown={(e) => { if (e.key === 'Enter' && name.trim()) submit(); if (e.key === 'Escape') onClose(); }} /></label>
      <label>Description<TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={3}
                placeholder="What this product is and who it serves" /></label>
      {why && <span role="alert" className="text-body" style={{ color: 'var(--error)' }}>{why}</span>}
      <div className="flex items-center gap-sm">
        <Button variant="primary" size="compact" disabled={!name.trim()} onClick={submit}>Create</Button>
        <Button variant="ghost" size="compact" onClick={onClose}>Cancel</Button>
      </div>
    </div>
  );
}

// ── the screen: routing only; the manifest's ChildNav (app/nav.tsx) is
//    the only way to switch between the two lists ─────────────────────

export function WorkScreen() {
  const { child, slug, stage } = useParams();
  const wired = useWired({ slices: ['projects'] });
  const version = useProjects((s) => s.version);
  const data = useProjects((s) => s.data);
  const conn = useLive((s) => s.conn);
  const owner = useLocalScratchpadOwner();
  const shell = useScratchpadPanel(owner);
  const [undo, setUndo] = useState<Undo | null>(null);
  const toastMessage = useMemo(() => undo ? { text: undo.text, label: 'Undo', run: undo.redo } : null, [undo]);
  const [creating, setCreating] = useState(false);
  const [createProduct, setCreateProduct] = useState('');
  const pageScroll = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (pageScroll.current) pageScroll.current.scrollTop = 0;
    setCreating(false);
  }, [child, slug]);

  const ready = wired.ready && version >= 0;
  const dead = conn === 'unreachable' || conn === 'reconnecting';

  if (child !== 'products' && child !== 'projects') return <Navigate replace to="/work/projects" />;

  let body: React.ReactNode;
  if (dead || (wired.ready && !wired.wired)) {
    // ERROR: the slice is not coming — say so, offer the retry, no toast
    body = <ErrorBlock what={dead ? "Couldn't reach Ginu — is the session running?" : "Couldn't read the vault — is the store mounted?"}
                       onRetry={() => location.reload()} />;
  } else if (!ready) {
    body = <DetailSkeleton />;
  } else if (child === 'products') {
    if (!slug && (data.products.length === 0 || creating)) {
      body = creating ? <ProductCreate onClose={() => setCreating(false)} /> : (
        <EmptyBlock title="No products yet" say="the payments team owns capture and the ledgers" onCreate={() => setCreating(true)}
                    what="A product is what your team owns — its repos, pipelines, docs." />
      );
    } else if (!slug) {
      body = <ProductsList products={data.products} projects={data.projects} onCreate={() => setCreating(true)} />;
    } else {
      const selected = slug ? data.products.find((p) => p.slug === slug) : undefined;
      body = selected ? <ProductDetail key={selected.slug} p={selected} projects={data.projects} onUndo={setUndo} />
        : <NoSelection kind="Product" slug={slug} onCreate={() => setCreating(true)} />;
    }
  } else {
    if (!slug && data.projects.length === 0) {
      body = <EmptyBlock title="No projects yet" say="let's start on the retry migration" onCreate={() => { setCreateProduct(''); setCreating(true); }}
                         what="A project is one effort — a migration, a feature." />;
    } else if (!slug) {
      body = <ProjectsList projects={data.projects} products={data.products} active={data.active}
                           onCreate={(product) => { setCreateProduct(product); setCreating(true); }} />;
    } else {
      const selected = slug ? data.projects.find((p) => p.slug === slug) : undefined;
      const stageName = (STAGES as readonly string[]).includes(stage ?? '') ? (stage as StageName) : undefined;
      body = selected && stage ? (
        stageName ? <StageFilePage key={`${selected.slug}/${stageName}`} p={selected} stage={stageName} /> : <Navigate replace to={`/work/projects/${selected.slug}`} />
      ) : selected ? <ProjectDetail key={selected.slug} p={selected} products={data.products} active={data.active} onUndo={setUndo} />
        : <NoSelection kind="Project" slug={slug} onCreate={() => setCreating(true)} />;
    }
  }

  return (
    <ScratchpadPush.Provider value={owner.local.getState().push}>
    <div className="work-screen work-design grid h-full"
         style={{ gridTemplateColumns: shell.columns, gridTemplateRows: 'minmax(0, 1fr)', transition: shell.transition }}>
        <Sheet level="sheet" ref={pageScroll} className="work-page-scroll">
        {slug && <div className="work-page-info">
          <InfoIcon surface={stage ? 'work-stage' : child === 'products' ? 'work-product' : 'work-project'} />
        </div>}
        {body}
      </Sheet>
      <ScratchpadColumn shell={shell} />
      <ScratchpadSheet shell={shell} full label="back to the page" />
      <ProjectCreateDialog open={creating && child === 'projects'} onClose={() => setCreating(false)} products={data.products ?? []} product={createProduct} />
      <ActionToast message={toastMessage} onDismiss={() => setUndo(null)} />
    </div>
    </ScratchpadPush.Provider>
  );
}
