/**
 * The workflow canvas's layout (`workflowcanvas`, task 69) — a pure
 * function from a definition to boxes and polylines, computed on every
 * render and **never stored**. A voice-built graph has no positions and
 * nobody is going to drag a node into place, so there is nothing to
 * persist and nothing to pay a model to decide.
 *
 * ## Why this is hand-rolled and not a graph-layout dependency
 *
 * The plan's flag 4 says to gut-check that call rather than reach for one
 * out of habit, so: a general DAG layout solves crossing minimisation over
 * an arbitrary digraph, and a workflow is not one.
 * `workflow_validate._check_edge` refuses any edge that points backwards
 * except a checkpoint's own outputs and an error hand-off, and
 * `workflow_steps_control` makes a loop **contain** its body rather than
 * wire a back-edge. So every forward edge already runs from an earlier
 * position in the list to a later one, which means the longest-path rank
 * of every node falls out of ONE pass in list order — the expensive part
 * of a layered layout is a problem this graph cannot pose.
 *
 * ## The algorithm, in four passes over one scope
 *
 * 1. **Rank** (the row). `rank(start) = 0`; relaxing each forward edge in
 *    list order gives the longest path, because a source is always
 *    finalised before it is read. A step nothing reaches — a normal state
 *    mid-interview, and only ever a warning in the validator — is parked
 *    on a row below everything ranked so far rather than piled on row 0.
 * 2. **Column** (the indent). A fan-out — a branch's cases, an `else`, a
 *    parallel `next` list — keeps its first target in the parent's column
 *    and indents each later one by one column. A node proposed several
 *    columns takes the **leftmost**, so a join walks back to the trunk
 *    instead of drifting right forever.
 * 3. **Pack**, then measure. Two nodes are never allowed to land in one
 *    cell (a collision is pushed right until it finds a free one), rows
 *    and columns are compacted so no empty gutter survives, and each
 *    column is as wide as its widest node — which is what lets a loop
 *    frame sit in the trunk without shoving the trunk sideways.
 * 4. **Route**. Straight down when the columns agree, one elbow through
 *    the row gap when they do not. A back-edge — only ever a checkpoint's
 *    "show me again" or an error hand-off — leaves the source's left side,
 *    runs up a reserved gutter and re-enters the target's left side, so it
 *    reads as the exception it is rather than crossing the flow.
 *
 * A `loop` recurses: its body is laid out as its own scope and inlined
 * into the loop's own box, which is therefore taller and wider than a
 * plain node. Nothing else knows loops exist — the loop is one step in its
 * parent's flow and is ranked, packed and routed like any other.
 */
import {
  outgoingEdges, type EdgeKind, type WorkflowDefinition, type WorkflowStep,
} from './graph';

/** Geometry, in CSS px. Deliberately fixed rather than measured: a layout
 *  that depends on rendered text is not a pure function, cannot be tested
 *  without a DOM, and re-flows differently at two zoom levels. The node
 *  renderer truncates to fit instead. */
export const NODE_W = 216;
export const NODE_H = 64;
export const COL_GAP = 32;
/** Wide enough for an edge's own label to sit in it without touching
 *  either box — the gap is where every label lives. */
export const ROW_GAP = 72;
/** The same gap when the flow runs left to right: a label is as wide as
 *  its words, and a node is 216px wide, so the rank gap that holds labels
 *  has to be wider than the 72px that holds them top to bottom. */
export const RANK_GAP_LR = 112;
/** Which way the flow reads. `TB` is the original top-to-bottom layout and
 *  the default; `LR` maps rank to x and the sibling lane to y. */
export type Direction = 'TB' | 'LR';
export interface LayoutOptions { direction?: Direction }
/** How far apart two elbows crossing the same gap are held. Without it a
 *  branch's three arms — and the three edges joining back afterwards —
 *  land their horizontal runs on one line and read as a single wire. */
export const BEND_STEP = 9;
/** the inset between a loop's frame and the body laid out inside it */
export const FRAME_PAD = 18;
/** the loop frame's own header strip — its `for each …` line, and the
 *  part of it that is clickable as the loop step itself */
export const FRAME_HEADER = 44;
/** the strip to the left of everything else that back-edges run up. Wide
 *  enough to hold their labels as well as their lanes, since a label that
 *  reaches out of the gutter lands on a node and hides its text. */
export const BACK_GUTTER = 88;
/** breathing room around the whole graph */
export const CANVAS_PAD = 16;

export interface Point { x: number; y: number }

export interface LayoutNode {
  id: string;
  kind: string;
  step: WorkflowStep;
  x: number; y: number; w: number; h: number;
  /** grid position within its own scope, after packing and compaction */
  row: number; col: number;
  /** 0 for the workflow's own steps, 1 inside a loop, 2 inside a loop
   *  inside a loop — what the renderer shades frames by */
  depth: number;
  isStart: boolean;
  /** present only on a `loop`: the region its body was laid out into,
   *  absolute like everything else. `headerH` is the strip above it. */
  container?: { x: number; y: number; w: number; h: number; headerH: number };
}

export interface LayoutEdge {
  from: string;
  to: string;
  kind: EdgeKind;
  label?: string;
  /** a checkpoint's return arrow or an error hand-off — drawn dashed, and
   *  routed up the gutter rather than through the flow */
  back: boolean;
  points: Point[];
  /** where the label sits, if there is one */
  labelAt: Point;
  /** the widest the label may be drawn. Set in left-to-right, where a label
   *  sits in the rank gap and must fit it; absent means the node width. */
  labelMaxW?: number;
}

export interface WorkflowLayout {
  nodes: LayoutNode[];
  edges: LayoutEdge[];
  width: number;
  height: number;
}

// ── pass 1 + 2: rank and column ──────────────────────────────────────────

interface Placed { step: WorkflowStep; index: number; row: number; col: number; w: number; h: number }

function rankAndColumn(steps: WorkflowStep[], start: string | undefined,
                       sizes: Map<string, { w: number; h: number }>): Placed[] {
  const order = new Map<string, number>();
  steps.forEach((s, i) => { if (!order.has(s.id)) order.set(s.id, i); });

  const row = new Map<string, number>();
  const col = new Map<string, number>();
  const entry = start && order.has(start) ? start : steps[0]?.id;
  // Seeded rather than discovered, for the case where the entry is not the
  // first step in the file. Relaxation still takes the max, so a step that
  // genuinely runs before the entry pushes the entry down instead of
  // sharing its row.
  if (entry) { row.set(entry, 0); col.set(entry, 0); }

  let deepest = -1;
  for (const step of steps) {
    if (!row.has(step.id)) {
      // Not the entry and nothing reached it: park it below the flow so
      // far rather than on top of the entry. Unreachable is a warning in
      // the validator, never a refusal, so this has to draw.
      row.set(step.id, step.id === entry ? 0 : deepest + 1);
      col.set(step.id, 0);
    }
    const myRow = row.get(step.id) as number;
    const myCol = col.get(step.id) as number;
    deepest = Math.max(deepest, myRow);

    let fanout = 0;
    for (const edge of outgoingEdges(step)) {
      const targetIndex = order.get(edge.to);
      if (targetIndex === undefined) continue;      // names a step that isn't here
      if (targetIndex <= (order.get(step.id) as number)) continue;  // a back-edge ranks nothing
      // The first target stays in this step's own column; each later one
      // indents by one. Longest path for the row, leftmost for the column,
      // so a join walks back to the trunk.
      row.set(edge.to, Math.max(row.get(edge.to) ?? 0, myRow + 1));
      col.set(edge.to, Math.min(col.get(edge.to) ?? Number.MAX_SAFE_INTEGER, myCol + fanout));
      fanout += 1;
    }
  }

  return steps.map((step, index) => ({
    step, index,
    row: row.get(step.id) ?? 0,
    col: col.get(step.id) ?? 0,
    w: sizes.get(step.id)?.w ?? NODE_W,
    h: sizes.get(step.id)?.h ?? NODE_H,
  }));
}

// ── pass 3: pack into a grid, then measure it ────────────────────────────

function pack(placed: Placed[]): void {
  const taken = new Set<string>();
  const inReadingOrder = [...placed].sort((a, b) =>
    a.row - b.row || a.col - b.col || a.index - b.index);
  for (const node of inReadingOrder) {
    while (taken.has(`${node.row}:${node.col}`)) node.col += 1;
    taken.add(`${node.row}:${node.col}`);
  }
  compact(placed, 'row');
  compact(placed, 'col');
}

/** Squeeze out unused rows/columns, preserving order — packing can push a
 *  node past a column nothing else uses, and an empty column would render
 *  as a gap nobody put there. */
function compact(placed: Placed[], axis: 'row' | 'col'): void {
  const used = [...new Set(placed.map((n) => n[axis]))].sort((a, b) => a - b);
  const remap = new Map(used.map((v, i) => [v, i]));
  for (const node of placed) node[axis] = remap.get(node[axis]) as number;
}

// ── the scope ────────────────────────────────────────────────────────────

function translate(nodes: LayoutNode[], edges: LayoutEdge[], dx: number, dy: number): void {
  for (const n of nodes) {
    n.x += dx; n.y += dy;
    if (n.container) { n.container.x += dx; n.container.y += dy; }
  }
  for (const e of edges) {
    e.points = e.points.map((p) => ({ x: p.x + dx, y: p.y + dy }));
    e.labelAt = { x: e.labelAt.x + dx, y: e.labelAt.y + dy };
  }
}

function layoutScope(steps: WorkflowStep[], start: string | undefined,
                     depth: number, dir: Direction): WorkflowLayout {
  const live = steps.filter((s) => s && typeof s.id === 'string' && s.id);
  if (live.length === 0) return { nodes: [], edges: [], width: 0, height: 0 };

  // A loop's size is its body's size, so children are laid out first.
  const children = new Map<string, WorkflowLayout>();
  const sizes = new Map<string, { w: number; h: number }>();
  for (const step of live) {
    if (step.kind === 'loop' && Array.isArray(step.body) && step.body.length > 0) {
      const child = layoutScope(step.body, step.body[0]?.id, depth + 1, dir);
      children.set(step.id, child);
      sizes.set(step.id, {
        w: Math.max(NODE_W, child.width + FRAME_PAD * 2),
        h: FRAME_HEADER + FRAME_PAD + child.height + FRAME_PAD,
      });
    } else {
      sizes.set(step.id, { w: NODE_W, h: NODE_H });
    }
  }

  const placed = rankAndColumn(live, start, sizes);
  pack(placed);

  // `row` is the rank and `col` the sibling lane. Top to bottom the rank
  // runs down the page (y) and lanes across it (x); left to right they swap
  // axes. Node sizes never swap: a box is the same box either way.
  const lr = dir === 'LR';
  const rankGap = lr ? RANK_GAP_LR : ROW_GAP;
  const colW: number[] = [];   // per lane: extent across the flow
  const rowH: number[] = [];   // per rank: extent along the flow
  for (const node of placed) {
    colW[node.col] = Math.max(colW[node.col] ?? (lr ? NODE_H : NODE_W), lr ? node.h : node.w);
    rowH[node.row] = Math.max(rowH[node.row] ?? (lr ? NODE_W : NODE_H), lr ? node.w : node.h);
  }
  const colX: number[] = [];
  let x = 0;
  for (let c = 0; c < colW.length; c += 1) { colX[c] = x; x += (colW[c] ?? NODE_W) + COL_GAP; }
  const rowY: number[] = [];
  let y = 0;
  for (let r = 0; r < rowH.length; r += 1) { rowY[r] = y; y += (rowH[r] ?? NODE_H) + rankGap; }

  const byId = new Map(live.map((s) => [s.id, s]));
  const order = new Map<string, number>();
  live.forEach((s, i) => { if (!order.has(s.id)) order.set(s.id, i); });
  const entry = start && byId.has(start) ? start : live[0].id;

  const nodes: LayoutNode[] = placed.map((p) => ({
    id: p.step.id,
    kind: String(p.step.kind ?? ''),
    step: p.step,
    // centred in its column, so a wide loop frame keeps the trunk
    // running down the middle instead of shouldering it aside
    x: lr ? Math.round(rowY[p.row])
          : Math.round(colX[p.col] + ((colW[p.col] ?? NODE_W) - p.w) / 2),
    y: lr ? Math.round(colX[p.col] + ((colW[p.col] ?? NODE_H) - p.h) / 2)
          : Math.round(rowY[p.row]),
    w: p.w,
    h: p.h,
    row: p.row,
    col: p.col,
    depth,
    // Only the workflow's own entry is "the start". A loop body has an
    // entry too, but calling it that on screen would say the run begins
    // there, which is the one thing it does not do.
    isStart: depth === 0 && p.step.id === entry,
  }));
  const nodeById = new Map(nodes.map((n) => [n.id, n]));

  const edges: LayoutEdge[] = [];
  const isBack = (fromId: string, toId: string) => {
    const from = order.get(fromId);
    const to = order.get(toId);
    return from !== undefined && to !== undefined && to <= from;
  };
  const backCount = live.reduce((n, step) => n + outgoingEdges(step)
    .filter((e) => nodeById.has(e.to) && isBack(step.id, e.to)).length, 0);
  const gutter = backCount > 0 ? BACK_GUTTER : 0;

  let backSeen = 0;
  for (const step of live) {
    const source = nodeById.get(step.id);
    if (!source) continue;
    let fanout = 0;
    for (const edge of outgoingEdges(step)) {
      const target = nodeById.get(edge.to);
      if (!target) continue;                       // names a step in another scope, or none
      if (isBack(step.id, edge.to)) {
        edges.push(routeBack(source, target, edge.kind, edge.label,
                             gutter, backSeen, backCount, dir));
        backSeen += 1;
      } else {
        edges.push(routeForward(source, target, edge.kind, edge.label,
                                source.col + fanout, dir));
      }
      fanout += 1;
    }
  }

  // Inline each loop's body now that the loop's own box is placed.
  const inlined: LayoutNode[] = [];
  for (const node of nodes) {
    const child = children.get(node.id);
    if (!child) continue;
    const innerX = node.x + Math.round((node.w - child.width) / 2);
    const innerY = node.y + FRAME_HEADER + FRAME_PAD;
    node.container = { x: innerX, y: innerY, w: child.width, h: child.height, headerH: FRAME_HEADER };
    translate(child.nodes, child.edges, innerX, innerY);
    inlined.push(...child.nodes);
    edges.push(...child.edges);
  }
  nodes.push(...inlined);

  // The back-edge gutter is on the left top to bottom and along the top
  // left to right: the side the flow does not run toward.
  if (gutter) translate(nodes, edges, lr ? 0 : gutter, lr ? gutter : 0);

  const right = Math.max(...nodes.map((n) => n.x + n.w));
  const height = Math.max(...nodes.map((n) => n.y + n.h));
  return lr
    ? { nodes, edges, width: right, height: Math.max(height, gutter + NODE_H) }
    : { nodes, edges, width: Math.max(right, gutter + NODE_W), height };
}

// ── pass 4: routing ──────────────────────────────────────────────────────

/**
 * `lane` separates elbows that would otherwise share one horizontal line.
 * It is `source column + fan-out index`, which covers both directions of
 * the problem with one number: a branch's arms all leave the same column
 * and differ by their index, and the edges joining back afterwards all
 * have index 0 and differ by their column.
 *
 * The label goes at the target end of the run, never the middle: two
 * targets are a whole column apart, so labels anchored there cannot
 * collide, while two midpoints of arms leaving one branch are only half a
 * column apart and do.
 */
function routeForward(source: LayoutNode, target: LayoutNode,
                      kind: EdgeKind, label: string | undefined,
                      lane: number, dir: Direction = 'TB'): LayoutEdge {
  if (dir === 'LR') {
    const sx = source.x + source.w;
    const sy = source.y + source.h / 2;
    const tx = target.x;
    const ty = target.y + target.h / 2;
    if (Math.abs(sy - ty) < 1) {
      return { from: source.id, to: target.id, kind, label, back: false,
               points: [{ x: sx, y: sy }, { x: tx, y: ty }],
               labelAt: { x: tx - RANK_GAP_LR / 2, y: sy }, labelMaxW: RANK_GAP_LR - 8 };
    }
    const middle = sx + Math.max(RANK_GAP_LR / 2, (tx - sx) / 2);
    const midX = Math.min(middle + lane * BEND_STEP, tx - BEND_STEP * 2);
    return {
      from: source.id, to: target.id, kind, label, back: false,
      points: [{ x: sx, y: sy }, { x: midX, y: sy }, { x: midX, y: ty }, { x: tx, y: ty }],
      // centred in the rank gap just before the target, and no wider than
      // it, so the label never reaches a box on either side
      labelAt: { x: tx - RANK_GAP_LR / 2, y: ty }, labelMaxW: RANK_GAP_LR - 8,
    };
  }
  const sx = source.x + source.w / 2;
  const sy = source.y + source.h;
  const tx = target.x + target.w / 2;
  const ty = target.y;
  if (Math.abs(sx - tx) < 1) {
    return { from: source.id, to: target.id, kind, label, back: false,
             points: [{ x: sx, y: sy }, { x: tx, y: ty }],
             labelAt: { x: sx, y: (sy + ty) / 2 } };
  }
  const middle = sy + Math.max(ROW_GAP / 2, (ty - sy) / 2);
  const midY = Math.min(middle + lane * BEND_STEP, ty - BEND_STEP * 2);
  return {
    from: source.id, to: target.id, kind, label, back: false,
    points: [{ x: sx, y: sy }, { x: sx, y: midY }, { x: tx, y: midY }, { x: tx, y: ty }],
    labelAt: { x: tx, y: (midY + ty) / 2 },
  };
}

/**
 * The one exception in the whole model: a checkpoint sending back to an
 * earlier step ("revise, then show me again"), or an error hand-off. Out
 * of the source's left side, up the reserved gutter, in at the target's
 * left side — never through the flow it is an exception to.
 *
 * Each back-edge in a scope gets its own lane across the gutter's width,
 * because two of them sharing one lane overlap for however far they run
 * together and read as a single wire with two ends. The label goes at the
 * gutter's own left edge rather than on the lane: left-aligned there it
 * can never reach a node, whichever lane its wire took.
 */
function routeBack(source: LayoutNode, target: LayoutNode,
                   kind: EdgeKind, label: string | undefined,
                   gutter: number, index: number, total: number,
                   dir: Direction = 'TB'): LayoutEdge {
  if (dir === 'LR') {
    // out of the source's top, along a reserved strip above everything,
    // in at the target's top
    const sx = source.x + source.w / 2;
    const tx = target.x + target.w / 2;
    const laneY = -Math.round((gutter * (index + 1)) / (total + 1));
    return {
      from: source.id, to: target.id, kind, label, back: true,
      points: [
        { x: sx, y: source.y },
        { x: sx, y: laneY },
        { x: tx, y: laneY },
        { x: tx, y: target.y },
      ],
      labelAt: { x: (sx + tx) / 2, y: -gutter + 8 },
    };
  }
  const sy = source.y + source.h / 2;
  const ty = target.y + target.h / 2;
  const lane = -Math.round((gutter * (index + 1)) / (total + 1));
  return {
    from: source.id, to: target.id, kind, label, back: true,
    points: [
      { x: source.x, y: sy },
      { x: lane, y: sy },
      { x: lane, y: ty },
      { x: target.x, y: ty },
    ],
    labelAt: { x: -gutter + 2, y: (sy + ty) / 2 },
  };
}

// ── the entry point ──────────────────────────────────────────────────────

/**
 * Lay out a whole definition. Safe on anything `ext.read` can hand over,
 * including a definition with no steps at all (an empty layout, which the
 * canvas renders as its empty state) — this is called on a half-built
 * workflow far more often than on a finished one.
 */
export function layoutWorkflow(def: WorkflowDefinition | null | undefined,
                               options: LayoutOptions = {}): WorkflowLayout {
  const steps = Array.isArray(def?.steps) ? (def?.steps as WorkflowStep[]) : [];
  const inner = layoutScope(steps, typeof def?.start === 'string' ? def.start : undefined, 0,
                            options.direction === 'LR' ? 'LR' : 'TB');
  if (inner.nodes.length === 0) return { nodes: [], edges: [], width: 0, height: 0 };
  translate(inner.nodes, inner.edges, CANVAS_PAD, CANVAS_PAD);
  return {
    nodes: inner.nodes,
    edges: inner.edges,
    width: inner.width + CANVAS_PAD * 2,
    height: inner.height + CANVAS_PAD * 2,
  };
}

/** The polyline `points` attribute for one edge. Here rather than in the
 *  component so the geometry has exactly one owner. */
export function polyline(edge: LayoutEdge): string {
  return edge.points.map((p) => `${p.x},${p.y}`).join(' ');
}

/** The arrowhead at an edge's far end, as a triangle pointing the way the
 *  last segment runs. Drawn per edge rather than through one shared SVG
 *  `<marker>` because a marker cannot inherit its edge's own stroke
 *  colour, and the colour is how a back-edge reads as an exception. */
export function arrowHead(edge: LayoutEdge, size = 6): string {
  const tip = edge.points[edge.points.length - 1];
  const before = edge.points[edge.points.length - 2] ?? tip;
  const dx = tip.x - before.x;
  const dy = tip.y - before.y;
  const len = Math.hypot(dx, dy) || 1;
  const ux = dx / len;
  const uy = dy / len;
  // back one arrow-length along the segment, then out to either side
  const bx = tip.x - ux * size;
  const by = tip.y - uy * size;
  const half = size * 0.6;
  return [
    `${tip.x},${tip.y}`,
    `${bx - uy * half},${by + ux * half}`,
    `${bx + uy * half},${by - ux * half}`,
  ].join(' ');
}
