/**
 * The run's graph (plan §4.2, D3): the workflow's canvas drawn read-only
 * from the definition the run actually used (its snapshot), each node
 * painted in its state with its duration under the title. Nothing is
 * editable and nothing starts; a click only selects a node, and flipping
 * the switch back to Timeline scrolls to it.
 *
 * Its own drawing, not `WorkflowCanvas`: that component is the editable
 * page's and carries its edit affordances. The geometry is shared —
 * `layoutWorkflow`, `polyline`, `arrowHead`.
 */
import type { WorkflowTimelineRow } from 'vori-types';
import { useMemo } from 'react';
import { Sheet } from '../../../components/Sheet';
import { stepLabel, type WorkflowDefinition } from '../graph';
import {
  NODE_W, arrowHead, layoutWorkflow, polyline, type LayoutEdge, type LayoutNode,
} from '../layout';
import { durationText } from '../runModel';
import { lastAttempts, stepStateWord, stepToken } from './timelineModel';

function edgeColor(e: LayoutEdge): string {
  if (e.kind === 'error') return 'var(--error)';
  if (e.back) return 'var(--fg-faint)';
  if (e.kind === 'case' || e.kind === 'else' || e.kind === 'option') return 'var(--accent)';
  return 'var(--fg-faint)';
}

function Node({ node, state, length, selected, onSelect }: {
  node: LayoutNode; state?: string; length: string; selected: boolean; onSelect: (id: string) => void;
}) {
  const painted = state ? `var(--${stepToken(state)})` : undefined;
  return (
    <Sheet
      level="raised" as="button" onClick={() => onSelect(node.id)}
      aria-pressed={selected} data-node={node.id} data-run-state={state ?? 'not-reached'}
      className="absolute flex flex-col justify-center gap-3xs overflow-hidden px-md text-left"
      style={{
        left: node.x, top: node.y, width: node.w, height: node.h,
        opacity: state ? 1 : 0.6,
      }}
    >
      {(selected || painted) && (
        <span aria-hidden className="pointer-events-none absolute inset-0 rounded-raised border-2"
              style={{ borderColor: selected ? 'var(--accent)' : painted }} />
      )}
      <span className="flex items-center gap-xs font-mono text-label uppercase text-fg-faint">
        {node.kind}
        {state && <span className="ml-auto shrink-0" style={{ color: painted }}>{stepStateWord(state)}</span>}
      </span>
      <span className="truncate text-body text-fg">{stepLabel(node.step)}</span>
      <span className="truncate font-mono text-body text-fg-muted">{length || ' '}</span>
    </Sheet>
  );
}

export function RunGraph({ definition, rows, now, selected, onSelect }: {
  definition: Record<string, unknown>;
  rows: WorkflowTimelineRow[];
  now: number;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const layout = useMemo(() => layoutWorkflow(definition as WorkflowDefinition), [definition]);
  const attempts = useMemo(() => lastAttempts(rows), [rows]);
  if (layout.nodes.length === 0) {
    return <div className="text-body text-fg-muted">This run has no recorded definition to draw.</div>;
  }
  const frames = layout.nodes.filter((n) => n.container).sort((a, b) => a.depth - b.depth);
  return (
    <Sheet level="well" className="max-h-[75vh] overflow-auto" data-run-graph>
      <div className="relative" style={{ width: layout.width, height: layout.height }}>
        {frames.map((n) => (
          <div key={`fill:${n.id}`} aria-hidden
               className="pointer-events-none absolute rounded-sm border border-dashed border-line"
               style={{ left: n.x, top: n.y, width: n.w, height: n.h }} />
        ))}
        <svg className="pointer-events-none absolute left-0 top-0" width={layout.width} height={layout.height} aria-hidden>
          {layout.edges.map((e, i) => (
            <g key={`${e.from}→${e.to}:${e.kind}:${i}`}>
              <polyline points={polyline(e)} fill="none" stroke={edgeColor(e)} strokeWidth={1.5}
                        strokeLinejoin="round" strokeDasharray={e.back ? '4 3' : undefined} />
              <polygon points={arrowHead(e)} fill={edgeColor(e)} />
            </g>
          ))}
        </svg>
        {layout.nodes.map((n) => {
          const a = attempts.get(n.id);
          const length = a ? (a.state === 'running' && a.started_at
            ? durationText(Math.max(0, now / 1000 - a.started_at)) : durationText(a.duration_s)) : '';
          return <Node key={n.id} node={n} state={a?.state} length={length}
                       selected={selected === n.id} onSelect={onSelect} />;
        })}
        {layout.edges.filter((e) => e.label).map((e, i) => (
          <span key={`label:${i}`} title={e.label}
                className={`pointer-events-none absolute -translate-y-1/2 truncate rounded-sm bg-sunken px-xs py-3xs font-mono text-body ${e.back ? '' : '-translate-x-1/2'}`}
                style={{ left: e.labelAt.x, top: e.labelAt.y, maxWidth: NODE_W, color: 'var(--fg-muted)' }}>
            {e.label}
          </span>
        ))}
      </div>
    </Sheet>
  );
}
