import { pendingAct } from '../../components/pendingAction';
/**
 * One project document: identity, current decision, stage files, tasks,
 * then the background, in that order; ProjectNow owns the single primary
 * operation.
 */

import { MoreHorizontal } from 'lucide-react';
import { Button } from '../../components/Button';
import { RolePill } from '../../components/StatusPill';
import { useEffect, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import type { StageName, WorkProduct, WorkProject } from 'vori-types';
import { ago } from '../../app/format';
import { useViewFacet } from '../../app/viewReport';
import { Tooltip } from '../../components/Tooltip';
import { useLive } from '../../store/live';
import { useReview } from '../../store/slices';
import { useWired } from '../../store/wired';
import { Doc } from './Doc';
import { BriefSection } from './BriefSection';
import { LearnedList } from './LearnedList';
import { ProjectActions } from './ProjectActions';
import { TasksSection } from './TasksSection';
import { ProjectNow } from './ProjectNow';
import { STAGES, projectStageLabel } from './projectFocus';
import { StageFiles } from './StageFiles';
import { DeleteDialog, type Undo } from './WorkScreen';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons'

function ActiveChip({ on, onClick }: { on: boolean; onClick?: () => void }) {
  const wired = useWired({ acts: ['set_active'] });
  if (!onClick) {
    return <Tag tone={on ? 'status' : 'neutral'} color="listening" className="shrink-0">active</Tag>;
  }
  return (
    <Tooltip content={on ? 'the active project on this machine — click to clear' : 'make this the active project'}>
      <Button variant={on ? 'secondary' : 'ghost'} size="compact" disabled={!wired.wired}
              onClick={(e) => { e.preventDefault(); e.stopPropagation(); onClick(); }}
              className="work-voice-context"
              aria-pressed={on}>
        {on ? 'Active for voice' : 'Make active for voice'}
      </Button>
    </Tooltip>
  );
}

export function ProjectDetail({ p, products, active, onUndo }: { p: WorkProject; products: WorkProduct[]; active: string; onUndo?: (u: Undo) => void }) {
  const review = useReview((s) => s.data.active);
  const [deleting, setDeleting] = useState(false);
  const [overflowOpen, setOverflowOpen] = useState(false);
  // A search jump to a stage file: `/work/projects/<slug>?open=<stage>` goes to
  // the stage file page; a stage this project has not written says so instead.
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const openStage = params.get('open');
  useEffect(() => {
    if (!openStage) return;
    const stage = (STAGES as readonly string[]).includes(openStage) ? (openStage as StageName) : null;
    if (stage && p.stages[stage]?.exists) { navigate(`/work/projects/${p.slug}/files/${stage}`, { replace: true }); return; }
    useLive.getState().toast(`${p.name} has no ${openStage} file.`, true);
    const next = new URLSearchParams(params);
    next.delete('open');
    setParams(next, { replace: true });
    // handled once per jump
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openStage, p.slug]);
  const product = products.find((x) => x.slug === p.product);
  const isActive = p.slug === active;
  useViewFacet('work', `project ${p.name} (${p.stage_label})`);
  const reviewingStage = review && String(review.agent ?? '').startsWith(`vori:projects/${p.slug}/`)
    ? String(review.agent).split('/').pop()?.replace(/\.md$/, '') ?? '' : '';

  return (
    <Doc>
      <header className="work-project-header">
        <div className="work-eyebrow">
          {product ? <Link to={`/work/products/${product.slug}`}>{product.name}</Link>
            : p.product ? 'Linked product unavailable' : 'Independent project'}
          <span>/</span><span>Project</span>
        </div>
        <div className="work-title-row">
          <h1>{p.name}</h1>
          <Button variant="ghost" size="compact" aria-label={`${p.name} actions`} onClick={() => setOverflowOpen(true)} className="work-icon-action">
            <MoreHorizontal size={ICON.nav} strokeWidth={1.5} />
          </Button>
        </div>
        <div className="work-project-meta">
          <span aria-label={`Current stage: ${projectStageLabel(p)}`}><RolePill role={projectStageLabel(p)} /></span>
          {p.status === 'active' && <ActiveChip on={isActive} onClick={() => pendingAct('set_active', { project: isActive ? '' : p.slug })} />}
          <span>Updated {ago(p.updated_at)}</span>
        </div>
      </header>

      <ProjectNow key={`now:${p.slug}`} project={p} />

      <StageFiles project={p} reviewingStage={reviewingStage} closed={p.status !== 'active'}
                  onOpen={(stage) => navigate(`/work/projects/${p.slug}/files/${stage}`)}
                  onCreated={(stage) => navigate(`/work/projects/${p.slug}/files/${stage}?edit=1`)} />

      <BriefSection key={`brief:${p.slug}`} p={p} />

      {p.stages.tasks.exists && <TasksSection key={`tasks:${p.slug}`} project={p} onUndo={onUndo} />}

      <LearnedList scope={`projects/${p.slug}`} />

      <ProjectActions key={`actions:${p.slug}`} open={overflowOpen} onClose={() => setOverflowOpen(false)} project={p} products={products} onDelete={() => setDeleting(true)} />
      <DeleteDialog open={deleting} scope={`projects/${p.slug}`} name={p.name} onClose={() => setDeleting(false)}
                    what="archive hides it and keeps everything, one click to restore" />
    </Doc>
  );
}
