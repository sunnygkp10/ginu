/**
 * The canvas (`workflowcanvas` task 69, editable by `workflowedit` task
 * 70) — the graph `layout.ts` computed, drawn. Nothing here drags or
 * connects by pointer — a click still just selects a step, and every
 * actual edit happens in the step inspector beside it, on blur, as an
 * ordinary act. Because nothing drags, no position is ever stored, which
 * is still the reason the layout can be recomputed on every render at no
 * cost: an edit reshapes the graph, not a coordinate.
 *
 * Two layers over one absolutely-sized box: an SVG that draws only edges
 * and arrowheads, and ordinary HTML nodes on top of it. HTML for the boxes
 * rather than `<text>` in the SVG on purpose — text in an SVG has to be
 * sized in user units, and a font size in this repo is a build failure
 * (`scripts/lint-type.mjs`, and the zoom preference that rule protects).
 * As HTML, every node's type is a role class and truncates itself.
 *
 * A loop's frame is `pointer-events-none` with only its header clickable,
 * so clicking a step inside a loop hits that step and not the frame it
 * happens to sit in.
 *
 * A node whose id names a `workflow_validate` problem or warning carries a
 * small warning glyph — the mechanical half of "rendered on the offending
 * node" (task 70's brief); the English message itself is a step away, on
 * that node's own inspector, through the shared `ValidationRefusal` — a
 * fixed 64px box has no room for prose without breaking the layout this
 * file was told not to touch. Every node transitions its position over
 * `--dur-swap`/`ease-move` (the app's one "on-screen movement" pair) so a
 * step landing mid-voice-build settles into place rather than jumping —
 * reduced-motion strips it for free, the same global rule every other
 * moving element here already relies on.
 */
import {
  Bell, Bot, CircleStop, Clock, GitBranch, Repeat, Sparkles, SquareTerminal,
  TriangleAlert, Workflow,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { Link } from 'react-router-dom';
import { stepDetail, stepLabel } from './graph';
import { stepStateLabel, taskHref, type StepRun, type StepRunState } from './format';
import {
  BACK_GUTTER, NODE_W, arrowHead, polyline,
  type Direction, type LayoutEdge, type LayoutNode, type WorkflowLayout,
} from './layout';
import { ICON } from '../../components/icons';
import { Sheet } from '../../components/Sheet';

/** `Sheet` types its props as plain HTML attributes, which has no `type`. */
const BUTTON = { type: 'button' } as object;

const NODE_TRANSITION = 'transition-[left,top,width,height] duration-swap ease-move';

const KIND_ICON: Record<string, LucideIcon> = {
  agent: Bot,
  skill: Sparkles,
  checkpoint: Clock,
  branch: GitBranch,
  loop: Repeat,
  call: SquareTerminal,
  subflow: Workflow,
  notify: Bell,
  wait: Clock,
  stop: CircleStop,
};

/** An edge's colour carries what kind of edge it is: the ordinary flow is
 *  the faint ink, a decision's arms are the accent, and the two that
 *  are exceptions to top-to-bottom — a checkpoint's return, an error
 *  hand-off — are the error colour and dashed, so they never read as part
 *  of the happy path. */
function edgeColor(edge: LayoutEdge): string {
  if (edge.kind === 'error') return 'var(--error)';
  if (edge.back) return 'var(--fg-faint)';
  if (edge.kind === 'case' || edge.kind === 'else' || edge.kind === 'option') return 'var(--accent)';
  return 'var(--fg-faint)';
}

function EdgeLayer({ layout }: { layout: WorkflowLayout }) {
  return (
    <svg
      className="pointer-events-none absolute left-0 top-0"
      width={layout.width}
      height={layout.height}
      aria-hidden
    >
      {layout.edges.map((edge, i) => {
        const color = edgeColor(edge);
        return (
          <g key={`${edge.from}→${edge.to}:${edge.kind}:${i}`}>
            <polyline
              points={polyline(edge)}
              fill="none"
              stroke={color}
              strokeWidth={1.5}
              strokeLinejoin="round"
              strokeDasharray={edge.back ? '4 3' : undefined}
            />
            <polygon points={arrowHead(edge)} fill={color} />
          </g>
        );
      })}
    </svg>
  );
}

function EdgeLabels({ layout }: { layout: WorkflowLayout }) {
  return (
    <>
      {layout.edges.filter((e) => e.label).map((edge, i) => (
        <Sheet
          as="span"
          level="well"
          key={`${edge.from}→${edge.to}:label:${i}`}
          title={edge.label}
          className={`pointer-events-none absolute -translate-y-1/2 truncate px-xs py-3xs font-mono text-label ${
            edge.back ? '' : '-translate-x-1/2'
          }`}
          style={{
            left: edge.labelAt.x,
            top: edge.labelAt.y,
            // A forward label is centred over the node it points at and
            // never wider than one, so two of them a column apart cannot
            // reach each other. A back-edge label is left-aligned in the
            // gutter and capped at its width, so it cannot reach a node.
            maxWidth: edge.back ? BACK_GUTTER - 8 : edge.labelMaxW ?? NODE_W,
            color: edge.kind === 'error' ? 'var(--error)' : 'var(--fg-muted)',
          }}
        >
          {edge.label}
        </Sheet>
      ))}
    </>
  );
}

function KindGlyph({ kind }: { kind: string }) {
  const Icon = KIND_ICON[kind];
  if (!Icon) return null;
  return <Icon size={ICON.inline} strokeWidth={1.5} />;
}

/** Room kept at the end of a step's last line for its "open task" link. */
const TASK_LINK_W = 96;

const STATE_COLOR: Record<StepRunState, string> = {
  done: 'var(--ok)', failed: 'var(--error)', running: 'var(--accent-text)',
  waiting: 'var(--fg-muted)', 'waiting-on-you': 'var(--accent-text)', 'waiting-lock': 'var(--fg-muted)',
};

function StepBox({ node, selected, hasProblem, run, onSelect }: {
  node: LayoutNode; selected: boolean; hasProblem: boolean; run?: StepRun;
  onSelect: (id: string) => void;
}) {
  const detail = stepDetail(node.step);
  return (
    <Sheet
      as="button"
      level="raised"
      {...BUTTON}
      onClick={() => onSelect(node.id)}
      aria-pressed={selected}
      className={`absolute flex flex-col justify-center gap-3xs overflow-hidden px-md text-left ${NODE_TRANSITION} transition-colors duration-micro`}
      style={{
        left: node.x, top: node.y, width: node.w, height: node.h,
        borderColor: selected ? 'var(--accent)' : hasProblem ? 'var(--error)'
          : run ? STATE_COLOR[run.state] : undefined,
        boxShadow: selected ? '0 0 0 1px var(--accent)' : undefined,
      }}
      data-run-state={run?.state}
    >
      <span className="flex items-center gap-xs font-mono text-label uppercase text-fg-faint">
        <KindGlyph kind={node.kind} />
        {node.kind}
        {node.isStart && <span className="text-fg-muted">· start</span>}
        {run && (
          <span className="ml-auto shrink-0" style={{ color: STATE_COLOR[run.state] }}
                title={run.state === 'waiting-lock' ? 'waiting for the merge: another branch holds the lock' : undefined}>
            {stepStateLabel(run.state)}
          </span>
        )}
        {hasProblem && (
          <span className="ml-auto shrink-0" style={{ color: 'var(--error)' }} title="this step has a validation problem — select it for detail">
            <TriangleAlert size={ICON.micro} strokeWidth={1.5} />
          </span>
        )}
      </span>
      <span className="truncate text-body text-fg">{stepLabel(node.step)}</span>
      {detail && (
        <span className="truncate font-mono text-label text-fg-faint"
              style={{ paddingRight: run?.task ? TASK_LINK_W : 0 }}>{detail}</span>
      )}
    </Sheet>
  );
}

/** A loop, drawn as the thing it is in the model: a frame that CONTAINS
 *  its body (`workflow_steps_control` — the body is a nested list, not a
 *  back-edge), so what a person sees on screen and what runs are the same
 *  shape.
 *
 *  The frame's fill is painted BELOW the edge layer, because it is a
 *  background: painted above, it hid the very edges its own body draws. */
function LoopFill({ node, selected }: { node: LayoutNode; selected: boolean }) {
  return (
    <div
      aria-hidden
      className={`pointer-events-none absolute rounded-sm border border-dashed bg-sheet ${NODE_TRANSITION} ${
        selected ? 'border-accent' : 'border-line'
      }`}
      style={{ left: node.x, top: node.y, width: node.w, height: node.h }}
    />
  );
}

function LoopHeader({ node, selected, hasProblem, onSelect }: {
  node: LayoutNode; selected: boolean; hasProblem: boolean; onSelect: (id: string) => void;
}) {
  return (
    <button
      type="button"
      onClick={() => onSelect(node.id)}
      aria-pressed={selected}
      className={`absolute flex items-center gap-xs overflow-hidden rounded-sm px-md text-left ${NODE_TRANSITION} transition-colors duration-micro hover:bg-hover`}
      style={{ left: node.x, top: node.y, width: node.w, height: node.container?.headerH ?? 0 }}
    >
      <span className="flex shrink-0 items-center gap-xs font-mono text-label uppercase text-fg-faint">
        <KindGlyph kind="loop" />
        loop
      </span>
      <span className="truncate text-body text-fg">{stepLabel(node.step)}</span>
      {hasProblem && (
        <span className="ml-auto shrink-0" style={{ color: 'var(--error)' }} title="this loop has a validation problem — select it for detail">
          <TriangleAlert size={ICON.micro} strokeWidth={1.5} />
        </span>
      )}
    </button>
  );
}

export function WorkflowCanvas({ layout, direction = 'TB', selected, problemStepIds, runStates, onSelect }: {
  layout: WorkflowLayout;
  /** top-to-bottom grows from the horizontal centre of the canvas, left-to-right from the vertical centre */
  direction?: Direction;
  selected: string | null;
  /** step ids `ext.workflow_report` named — task 70's inline validation,
   *  drawn as a warning glyph rather than the offending node growing to
   *  fit prose (see the module docstring). */
  problemStepIds: ReadonlySet<string>;
  /** a live run's per-step state, when one is going (`stepRunStates`) */
  runStates?: ReadonlyMap<string, StepRun>;
  onSelect: (id: string) => void;
}) {
  // Three bands, back to front: every loop's fill, then the one edge
  // layer, then everything a person can click. Depth ascending inside the
  // fills so a nested loop's frame sits on its parent's rather than under
  // it — a scope's own nodes are always laid out before the bodies inlined
  // into them, so depth alone is enough to order them.
  const frames = layout.nodes.filter((n) => n.container).sort((a, b) => a.depth - b.depth);
  return (
    <div className={`relative shrink-0 ${direction === 'LR' ? 'my-auto' : 'mx-auto'}`} data-direction={direction} style={{ width: layout.width, height: layout.height }}>
      {frames.map((node) => (
        <LoopFill key={`fill:${node.id}`} node={node} selected={selected === node.id} />
      ))}
      <EdgeLayer layout={layout} />
      {layout.nodes.map((node) => (
        node.container
          ? (
            <LoopHeader
              key={node.id} node={node} selected={selected === node.id}
              hasProblem={problemStepIds.has(node.id)} onSelect={onSelect}
            />
          )
          : (
            <StepBox
              key={node.id} node={node} selected={selected === node.id}
              hasProblem={problemStepIds.has(node.id)} run={runStates?.get(node.id)}
              onSelect={onSelect}
            />
          )
      ))}
      {layout.nodes.filter((n) => !n.container && runStates?.get(n.id)?.task).map((n) => (
        <Link
          key={`task:${n.id}`}
          to={taskHref(runStates!.get(n.id)!.task!)}
          title="open the task this step started"
          className="absolute truncate rounded-sm px-xs font-mono text-label uppercase text-accent-text hover:bg-hover"
          style={{ left: n.x + n.w - TASK_LINK_W, top: n.y + n.h - 22, width: TASK_LINK_W - 4, textAlign: 'right' }}
        >
          open task ↗
        </Link>
      ))}
      <EdgeLabels layout={layout} />
    </div>
  );
}
