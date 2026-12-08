import { Presence } from '../../components/Presence';
import { ArrowRight } from 'lucide-react';
import { Button } from '../../components/Button';
import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { WorkProject } from 'vori-types';
import { connection } from '../../connection/connection';
import { markUserGesture } from '../../scratchpad/occupant';
import { useAgents, useReview } from '../../store/slices';
import { useWired } from '../../store/wired';
import { boardPath } from './taskBinding';
import { projectFocus } from './projectFocus';
import { StatusDot } from '../../components/StatusDot';
import { ICON } from '../../components/icons'

/** The current decision precedes the background. No new acts or approval
 * surface: the primary button opens the existing editor or board detail. */
export function ProjectNow({ project }: { project: WorkProject }) {
  const agents = useAgents();
  const review = useReview();
  const focus = projectFocus(project, agents.version >= 0 ? agents.data.agents : null,
    review.version >= 0 ? review.data : null);
  const navigate = useNavigate();
  const action = focus.action;
  const needs = action?.kind === 'review' ? ['stage_review'] : action?.kind === 'note' ? ['note_edit'] : [];
  const wired = useWired({ acts: needs });
  const [pending, setPending] = useState(false);
  const pendingRef = useRef(false);
  const [error, setError] = useState('');
  useEffect(() => setError(''), [action?.kind, action?.label]);
  const editing = action?.kind === 'review' || action?.kind === 'note';
  const reason = editing && focus.reviewBusy ? 'Another review is open. Finish it or choose “Not now” in the review editor first.'
    : editing && !wired.wired ? 'The review editor is unavailable on this connection.' : '';

  const act = () => {
    if (!action || pendingRef.current) return;
    setError('');
    if (action.kind === 'board') {
      navigate(boardPath(project.slug, action.status, action.task));
      return;
    }
    pendingRef.current = true;
    setPending(true);
    markUserGesture();
    const done = (ok: boolean, why: string) => {
      pendingRef.current = false;
      setPending(false);
      if (!ok) setError(why || 'The editor could not open. Try again.');
    };
    if (action.kind === 'review') connection.act('stage_review', { project: project.slug, stage: action.stage }, done);
    else connection.act('note_edit', { scope: `projects/${project.slug}` }, done);
  };
  const title = focus.state === 'Draft available' ? `Continue the ${project.stage}` : focus.state;
  return (
    <section aria-label="Current project state" className={`work-next-action ${focus.tone === 'working' ? 'is-working' : ''}`}>
      <div className="work-next-copy">
        <span className="work-kicker">{focus.tone === 'working' ? 'In motion' : project.status !== 'active' ? 'Project status' : 'Your next step'}</span>
        <h2>{title}</h2>
        <p>{focus.you}</p>
        <Presence>{focus.detail && <p className="work-next-detail">{focus.detail}</p>}</Presence>
        <div className="work-next-meta"><StatusDot color={focus.tone === 'working' ? 'ok' : 'fg-muted'} /><span>{focus.activity}</span></div>
      </div>
      {action && <Button pending={pending} variant="primary" size="touch" className="work-next-cta inline-flex items-center justify-center gap-md" disabled={pending || Boolean(reason)} onClick={act}>
        {pending ? 'Opening editor…' : action.label}<ArrowRight aria-hidden size={ICON.control} />
      </Button>}
      <p className="work-next-after"><span>Up next</span>{focus.next}</p>
      <Presence>{reason && <p className="work-next-notice">{reason}</p>}</Presence>
      <Presence>{error && <p role="alert" className="work-next-error">{error}</p>}</Presence>
    </section>
  );
}
