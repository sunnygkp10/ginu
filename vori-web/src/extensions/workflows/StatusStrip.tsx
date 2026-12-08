/**
 * The status strip under the workflow page's header (plan §4.3, D7): state,
 * the step in flight by title, elapsed, "step 7 of 22", and the last verdict.
 * A raised card with an accent edge while the run is live; once it ends it
 * stays, with the end state and the reason, until the page is left.
 */
import { Link } from 'react-router-dom';
import { Card } from '../../components/Card';
import { StatusDot } from '../../components/StatusDot';
import { TONE_COLOR } from './runModel';
import { stateWord, type StripModel } from './stripModel';

const DOT: Record<string, string> = {
  accent: 'accent', muted: 'fg-muted', warning: 'speaking', ok: 'ok', error: 'error',
};

export function StatusStrip({ model, slug }: { model: StripModel; slug: string }) {
  return (
    <Card
      size="compact"
      aria-label="run status"
      data-strip-state={model.state}
      data-strip-live={model.live || undefined}
      style={model.live ? { boxShadow: 'inset 3px 0 0 var(--accent)' } : undefined}
    >
      <div className="flex flex-wrap items-center gap-x-md gap-y-3xs">
        <span className="flex items-center gap-xs text-body font-medium"
              style={{ color: TONE_COLOR[model.tone] }}>
          <StatusDot color={DOT[model.tone]} />
          {stateWord(model.state)}
        </span>
        {model.headline && <span className="min-w-0 text-body text-fg">{model.headline}</span>}
        <span className="flex-1" />
        <Link to={`/extensions/workflows/${slug}/runs/${encodeURIComponent(model.runId)}`}
              className="text-body text-accent-text hover:underline">
          Open run
        </Link>
      </div>
      {model.last && <p className="mt-3xs min-w-0 text-body text-fg-muted">Last: {model.last}</p>}
    </Card>
  );
}
