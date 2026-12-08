/** One project as a card (design §3): a header row (the project icon the side
 *  nav uses, the title, a badge only when the status is NOT active), then
 *  fixed rows: the brief, a quiet meta line, task progress. Every row is always
 *  reserved so all cards share one height. The whole card is one
 *  link; no actions. */
import { FolderKanban } from 'lucide-react';
import { Link } from 'react-router-dom';
import type { WorkProject } from 'vori-types';
import { ago } from '../../app/format';
import { Card } from '../../components/Card';
import { ICON } from '../../components/icons';
import { StatusDot } from '../../components/StatusDot';
import { Tag } from '../../components/Tag';
import { taskProgress } from './projectList';

const STATUS: Record<string, { label: string; color?: string }> = {
  active: { label: 'Active', color: 'listening' },
  complete: { label: 'Complete', color: 'ok' },
  cancelled: { label: 'Cancelled' },
  archived: { label: 'Archived' },
};

export function ProjectCard({ project: p, productName, activeForVoice }: {
  project: WorkProject;
  /** the owning product's name; undefined for a standalone project */
  productName?: string;
  activeForVoice?: boolean;
}) {
  const st = STATUS[p.status] ?? { label: p.status };
  const progress = taskProgress(p);
  const complete = p.status === 'complete' || (progress !== null && progress.done === progress.total);
  const brief = p.summary ?? '';
  return (
    <Card as={Link} to={`/work/projects/${p.slug}`} dense className="flex h-full flex-col gap-xs transition hover:bg-hover-soft">
      <span className="flex items-center gap-sm">
        <FolderKanban size={ICON.control} strokeWidth={1.5} aria-hidden className="shrink-0 text-fg-muted" />
        <span className="min-w-0 flex-1 truncate text-subhead font-semibold text-fg">{p.name}</span>
        {activeForVoice && <StatusDot color="listening" label="Active for voice" />}
        {p.status !== 'active' && <Tag tone={st.color ? 'status' : 'neutral'} color={st.color} className="shrink-0">{st.label}</Tag>}
      </span>
      <span className="truncate text-body text-fg-muted">{brief || '\u00a0'}</span>
      <span className="truncate text-body text-fg-faint">{productName ? `${productName} · ` : ''}updated {ago(p.updated_at)}</span>
      {progress ? (
        <span data-slot="progress" className="flex items-center gap-sm">
          <span role="progressbar" aria-label="Tasks done" aria-valuemin={0} aria-valuemax={progress.total} aria-valuenow={progress.done}
                className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-sm bg-hover">
            <span className="block h-full" style={{ width: `${(progress.done / progress.total) * 100}%`, background: `var(--${complete ? 'ok' : 'fg-muted'})` }} />
          </span>
          <span className="shrink-0 text-body text-fg-muted">{progress.done} of {progress.total} tasks</span>
        </span>
      ) : (
        <span data-slot="progress" className="truncate text-body text-fg-muted">No tasks yet</span>
      )}
    </Card>
  );
}
