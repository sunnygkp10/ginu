/**
 * The canvas layout, tested as the pure function it is — no DOM, no
 * render. Three shapes the plan names (a plain sequence, a branch, a
 * loop), plus the one back-edge the model allows, plus the invariant that
 * matters more than any single assertion: **no two nodes ever overlap**.
 */
import { describe, expect, test } from 'vitest';
import {
  BRANCH, CHECKPOINT_RETURN, LOOP, SEQUENCE, SAMPLE_GRAPHS,
} from './sampleGraphs';
import {
  FRAME_HEADER, NODE_H, NODE_W, RANK_GAP_LR, ROW_GAP, layoutWorkflow, polyline,
  type LayoutNode, type WorkflowLayout,
} from './layout';

function node(layout: WorkflowLayout, id: string): LayoutNode {
  const found = layout.nodes.find((n) => n.id === id);
  if (!found) throw new Error(`no node ${id} in [${layout.nodes.map((n) => n.id).join(', ')}]`);
  return found;
}

function overlaps(a: LayoutNode, b: LayoutNode): boolean {
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

/** A loop's body nodes are inside its frame, so "no overlap" is only true
 *  between nodes at the same depth, or between a node and a frame it is
 *  not contained by. Containment is checked separately. */
function siblingsOverlap(layout: WorkflowLayout): [string, string] | null {
  for (const a of layout.nodes) {
    for (const b of layout.nodes) {
      if (a === b || a.depth !== b.depth) continue;
      if (overlaps(a, b)) return [a.id, b.id];
    }
  }
  return null;
}

import DESIGN_BUILD from './sampleDefinitions/design-build.json';
import CATALOGUE_REBUILD from './sampleDefinitions/catalogue-rebuild.json';

describe('a plain sequence', () => {
  const layout = layoutWorkflow(SEQUENCE);

  test('every step is one row below the last, in the same column', () => {
    const ids = ['gather', 'summarise', 'tell-user'];
    const rows = ids.map((id) => node(layout, id).row);
    expect(rows).toEqual([0, 1, 2]);
    expect(new Set(ids.map((id) => node(layout, id).col))).toEqual(new Set([0]));
  });

  test('they line up horizontally and descend', () => {
    const [a, b, c] = ['gather', 'summarise', 'tell-user'].map((id) => node(layout, id));
    expect(a.x).toBe(b.x);
    expect(b.x).toBe(c.x);
    expect(a.y).toBeLessThan(b.y);
    expect(b.y).toBeLessThan(c.y);
    expect(b.y - a.y).toBe(NODE_H + ROW_GAP);
  });

  test('the first step is marked as the start', () => {
    expect(node(layout, 'gather').isStart).toBe(true);
    expect(node(layout, 'summarise').isStart).toBe(false);
  });

  test('each edge is a straight drop between the two boxes', () => {
    expect(layout.edges).toHaveLength(2);
    for (const edge of layout.edges) {
      expect(edge.back).toBe(false);
      expect(edge.points).toHaveLength(2);
      expect(edge.points[0].x).toBe(edge.points[1].x);
      const from = node(layout, edge.from);
      const to = node(layout, edge.to);
      expect(edge.points[0].y).toBe(from.y + from.h);
      expect(edge.points[1].y).toBe(to.y);
    }
  });

  test('the whole graph is exactly as tall as its three rows', () => {
    const tail = node(layout, 'tell-user');
    expect(layout.height).toBe(tail.y + tail.h + /* trailing pad */ 16);
  });
});

describe('a branch', () => {
  const layout = layoutWorkflow(BRANCH);

  test('each arm gets its own indented column, leftmost first', () => {
    expect(node(layout, 'how-bad').col).toBe(0);
    expect(node(layout, 'wake-user').col).toBe(0);
    expect(node(layout, 'just-log').col).toBe(1);
    expect(node(layout, 'open-a-task').col).toBe(2);
    expect(node(layout, 'wake-user').x).toBeLessThan(node(layout, 'just-log').x);
    expect(node(layout, 'just-log').x).toBeLessThan(node(layout, 'open-a-task').x);
  });

  test('the three arms sit on one row and the join is below them', () => {
    const arms = ['wake-user', 'just-log', 'open-a-task'].map((id) => node(layout, id));
    expect(new Set(arms.map((n) => n.row))).toEqual(new Set([2]));
    expect(node(layout, 'done').row).toBe(3);
  });

  test('the join walks back to the trunk rather than drifting right', () => {
    expect(node(layout, 'done').col).toBe(0);
  });

  test('the case conditions are the words on the edges, short enough to read', () => {
    const labels = layout.edges.filter((e) => e.from === 'how-bad').map((e) => e.label);
    expect(labels).toEqual([
      'look.severity is high',
      'look.severity is low',
      'otherwise',
    ]);
  });

  test('the arms do not stack their elbows on one line', () => {
    const bends = layout.edges
      .filter((e) => e.from === 'how-bad' && e.points.length === 4)
      .map((e) => e.points[1].y);
    expect(new Set(bends).size).toBe(bends.length);
  });

  test('the edges joining back afterwards are separated the same way', () => {
    const bends = layout.edges
      .filter((e) => e.to === 'done' && e.points.length === 4)
      .map((e) => e.points[1].y);
    expect(new Set(bends).size).toBe(bends.length);
  });

  test('a label sits over the step it leads to, not between the two', () => {
    for (const edge of layout.edges.filter((e) => e.label && e.points.length === 4)) {
      const target = node(layout, edge.to);
      expect(edge.labelAt.x).toBe(target.x + target.w / 2);
      expect(edge.labelAt.y).toBeLessThan(target.y);
    }
  });

  test('an edge that changes column is an elbow through the row gap', () => {
    const toLog = layout.edges.find((e) => e.from === 'how-bad' && e.to === 'just-log');
    expect(toLog?.points).toHaveLength(4);
    expect(toLog?.points[0].x).toBe(toLog?.points[1].x);
    expect(toLog?.points[1].y).toBe(toLog?.points[2].y);
    expect(toLog?.points[2].x).toBe(toLog?.points[3].x);
  });

  test('nothing overlaps', () => {
    expect(siblingsOverlap(layout)).toBeNull();
  });
});

describe('a loop', () => {
  const layout = layoutWorkflow(LOOP);

  test('the loop is a frame, taller than a plain step, holding its body', () => {
    const loop = node(layout, 'each-repo');
    expect(loop.h).toBeGreaterThan(NODE_H);
    expect(loop.container).toBeDefined();
    expect(loop.container?.headerH).toBe(FRAME_HEADER);
  });

  test('the body is laid out inside the frame, one depth in', () => {
    const loop = node(layout, 'each-repo');
    for (const id of ['scan', 'note-it']) {
      const body = node(layout, id);
      expect(body.depth).toBe(1);
      expect(body.x).toBeGreaterThanOrEqual(loop.x);
      expect(body.y).toBeGreaterThanOrEqual(loop.y + FRAME_HEADER);
      expect(body.x + body.w).toBeLessThanOrEqual(loop.x + loop.w);
      expect(body.y + body.h).toBeLessThanOrEqual(loop.y + loop.h);
    }
  });

  test('the body flows top-to-bottom inside the frame like any other scope', () => {
    expect(node(layout, 'scan').y).toBeLessThan(node(layout, 'note-it').y);
    expect(layout.edges.some((e) => e.from === 'scan' && e.to === 'note-it')).toBe(true);
  });

  test('the step after the loop clears the whole frame, not just its header', () => {
    const loop = node(layout, 'each-repo');
    const after = node(layout, 'wrap-up');
    expect(after.y).toBeGreaterThanOrEqual(loop.y + loop.h);
  });

  test('the loop still takes part in its parent flow as one step', () => {
    expect(node(layout, 'list-repos').row).toBe(0);
    expect(node(layout, 'each-repo').row).toBe(1);
    expect(node(layout, 'wrap-up').row).toBe(2);
    expect(layout.edges.some((e) => e.from === 'list-repos' && e.to === 'each-repo')).toBe(true);
    expect(layout.edges.some((e) => e.from === 'each-repo' && e.to === 'wrap-up')).toBe(true);
  });

  test('nothing overlaps', () => {
    expect(siblingsOverlap(layout)).toBeNull();
  });
});

describe("a checkpoint's return arrow", () => {
  const layout = layoutWorkflow(CHECKPOINT_RETURN);

  test("the output naming an earlier step is drawn as a back-edge", () => {
    const back = layout.edges.find((e) => e.from === 'show-user' && e.to === 'draft');
    expect(back?.back).toBe(true);
    expect(back?.label).toBe('revise');
    expect(back?.points).toHaveLength(4);
  });

  test('it runs up a gutter left of every node instead of through the flow', () => {
    const back = layout.edges.find((e) => e.from === 'show-user' && e.to === 'draft');
    const lane = back?.points[1].x ?? 0;
    expect(lane).toBeGreaterThan(0);
    for (const n of layout.nodes) expect(lane).toBeLessThan(n.x);
  });

  test('two back-edges get their own lane rather than sharing one wire', () => {
    const lanes = layout.edges.filter((e) => e.back).map((e) => e.points[1].x);
    expect(lanes).toHaveLength(2);
    expect(new Set(lanes).size).toBe(2);
  });

  test('their labels sit in the gutter, never reaching a node', () => {
    for (const edge of layout.edges.filter((e) => e.back)) {
      expect(edge.labelAt.x).toBeLessThan(Math.min(...layout.nodes.map((n) => n.x)));
    }
  });

  test('a forward output is an ordinary edge', () => {
    const forward = layout.edges.find((e) => e.from === 'show-user' && e.to === 'publish');
    expect(forward?.back).toBe(false);
    expect(forward?.label).toBe('send it');
  });

  test('an on-error hand-off to an earlier step is a back-edge too', () => {
    const err = layout.edges.find((e) => e.from === 'publish' && e.to === 'draft');
    expect(err?.kind).toBe('error');
    expect(err?.back).toBe(true);
  });

  test('a back-edge never ranks anything — the flow stays three rows', () => {
    expect(node(layout, 'draft').row).toBe(0);
    expect(node(layout, 'show-user').row).toBe(1);
    expect(node(layout, 'publish').row).toBe(2);
  });
});

describe('whatever it is handed', () => {
  test('a definition with no steps lays out as nothing', () => {
    const empty = layoutWorkflow({ slug: 'x', steps: [] });
    expect(empty.nodes).toEqual([]);
    expect(empty.width).toBe(0);
    expect(empty.height).toBe(0);
  });

  test('null, undefined and a missing steps list are all survivable', () => {
    for (const def of [null, undefined, {}, { steps: undefined }]) {
      expect(layoutWorkflow(def as never).nodes).toEqual([]);
    }
  });

  test('a step naming one that does not exist drops the edge, not the node', () => {
    const layout = layoutWorkflow({
      start: 'a',
      steps: [{ id: 'a', kind: 'notify', message: 'hi', next: 'ghost' }],
    });
    expect(layout.nodes).toHaveLength(1);
    expect(layout.edges).toHaveLength(0);
  });

  test('a step nothing reaches is parked below the flow, never on top of it', () => {
    const layout = layoutWorkflow({
      start: 'a',
      steps: [
        { id: 'a', kind: 'notify', message: 'one', next: 'b' },
        { id: 'b', kind: 'stop' },
        { id: 'orphan', kind: 'notify', message: 'nothing reaches me' },
      ],
    });
    expect(node(layout, 'orphan').row).toBe(2);
    expect(siblingsOverlap(layout)).toBeNull();
  });

  test('every sample lays out without overlapping and within its own bounds', () => {
    for (const [name, def] of Object.entries(SAMPLE_GRAPHS)) {
      const layout = layoutWorkflow(def);
      expect(siblingsOverlap(layout), name).toBeNull();
      for (const n of layout.nodes) {
        expect(n.x + n.w, `${name}/${n.id}`).toBeLessThanOrEqual(layout.width);
        expect(n.y + n.h, `${name}/${n.id}`).toBeLessThanOrEqual(layout.height);
        expect(n.w).toBeGreaterThanOrEqual(NODE_W);
      }
    }
  });
});

describe('polyline', () => {
  test('is the points attribute an SVG wants, in order', () => {
    const layout = layoutWorkflow(SEQUENCE);
    const edge = layout.edges[0];
    expect(polyline(edge)).toBe(edge.points.map((p) => `${p.x},${p.y}`).join(' '));
    expect(polyline(edge).split(' ')).toHaveLength(edge.points.length);
  });
});

// ── orientation (workflow redesign X1) ──────────────────────────────────

describe('left to right', () => {
  const LR = { direction: 'LR' as const };

  test('top to bottom stays the default: passing it explicitly changes nothing', () => {
    for (const def of Object.values(SAMPLE_GRAPHS)) {
      expect(layoutWorkflow(def, { direction: 'TB' })).toEqual(layoutWorkflow(def));
    }
  });

  test('a sequence runs along x, one rank per step, in one lane', () => {
    const layout = layoutWorkflow(SEQUENCE, LR);
    const [a, b, c] = ['gather', 'summarise', 'tell-user'].map((id) => node(layout, id));
    expect([a.row, b.row, c.row]).toEqual([0, 1, 2]);
    expect(a.y).toBe(b.y);
    expect(b.y).toBe(c.y);
    expect(b.x - a.x).toBe(NODE_W + RANK_GAP_LR);
    expect(layout.width).toBe(c.x + c.w + 16);
  });

  test('forward edges leave the right side and enter the left side', () => {
    const layout = layoutWorkflow(SEQUENCE, LR);
    for (const edge of layout.edges) {
      const from = node(layout, edge.from);
      const to = node(layout, edge.to);
      expect(edge.points[0]).toEqual({ x: from.x + from.w, y: from.y + from.h / 2 });
      expect(edge.points[edge.points.length - 1]).toEqual({ x: to.x, y: to.y + to.h / 2 });
    }
  });

  test('a branch fans out down the page, arms in rank order, join back on the trunk lane', () => {
    const layout = layoutWorkflow(BRANCH, LR);
    const arms = ['wake-user', 'just-log', 'open-a-task'].map((id) => node(layout, id));
    expect(new Set(arms.map((n) => n.row))).toEqual(new Set([2]));
    expect(arms[0].y).toBeLessThan(arms[1].y);
    expect(arms[1].y).toBeLessThan(arms[2].y);
    expect(node(layout, 'done').col).toBe(0);
    expect(node(layout, 'done').x).toBeGreaterThan(arms[0].x);
    // labels sit in the rank gap, left of the box they lead to
    for (const edge of layout.edges.filter((e) => !e.back && e.label)) {
      const to = node(layout, edge.to);
      expect(edge.labelAt.x).toBeLessThan(to.x);
    }
  });

  test('a loop keeps its body inside its frame', () => {
    const layout = layoutWorkflow(LOOP, LR);
    for (const frame of layout.nodes.filter((n) => n.container)) {
      const c = frame.container!;
      expect(c.x).toBeGreaterThanOrEqual(frame.x);
      expect(c.y).toBeGreaterThanOrEqual(frame.y + c.headerH);
      expect(c.x + c.w).toBeLessThanOrEqual(frame.x + frame.w);
      expect(c.y + c.h).toBeLessThanOrEqual(frame.y + frame.h);
    }
    expect(siblingsOverlap(layout)).toBeNull();
  });

  test('a back edge runs along a strip above the flow, not through it', () => {
    const layout = layoutWorkflow(CHECKPOINT_RETURN, LR);
    const back = layout.edges.filter((e) => e.back);
    expect(back.length).toBeGreaterThan(0);
    const top = Math.min(...layout.nodes.map((n) => n.y));
    for (const edge of back) {
      const lane = edge.points[1].y;
      expect(lane).toBeLessThan(top);
      expect(lane).toBeGreaterThanOrEqual(0);
      expect(edge.points[1].y).toBe(edge.points[2].y);
    }
    expect(siblingsOverlap(layout)).toBeNull();
  });

  test('every sample graph is free of overlapping boxes, and every edge lands on its boxes', () => {
    for (const def of Object.values(SAMPLE_GRAPHS)) {
      const layout = layoutWorkflow(def, LR);
      expect(siblingsOverlap(layout)).toBeNull();
      for (const edge of layout.edges) {
        for (const p of edge.points) {
          expect(p.x).toBeGreaterThanOrEqual(0);
          expect(p.y).toBeGreaterThanOrEqual(0);
          expect(p.x).toBeLessThanOrEqual(layout.width);
          expect(p.y).toBeLessThanOrEqual(layout.height);
        }
      }
    }
  });

  test.each([
    ['design-build (89 steps)', DESIGN_BUILD],
    ['catalogue-rebuild (22 steps)', CATALOGUE_REBUILD],
  ])('%s: no overlapping boxes in either direction, all steps drawn', (_name, def) => {
    for (const direction of ['TB', 'LR'] as const) {
      const layout = layoutWorkflow(def as never, { direction });
      expect(layout.nodes).toHaveLength((def as { steps: unknown[] }).steps.length);
      expect(siblingsOverlap(layout)).toBeNull();
      expect(layout.width).toBeGreaterThan(0);
      expect(layout.height).toBeGreaterThan(0);
    }
  });

  test('left to right is wider than tall for a long sequence, and the reverse top to bottom', () => {
    const tb = layoutWorkflow(DESIGN_BUILD as never);
    const lr = layoutWorkflow(DESIGN_BUILD as never, LR);
    expect(tb.height).toBeGreaterThan(tb.width);
    expect(lr.width).toBeGreaterThan(lr.height);
  });
  test('left to right: no forward edge label reaches a node, on both real workflows', () => {
    const LABEL_H = 24;
    for (const def of [DESIGN_BUILD, CATALOGUE_REBUILD]) {
      const layout = layoutWorkflow(def as never, LR);
      const labelled = layout.edges.filter((e) => e.label && !e.back);
      expect(labelled.length).toBeGreaterThan(0);
      for (const e of labelled) {
        const w = e.labelMaxW ?? NODE_W;
        const box = { l: e.labelAt.x - w / 2, r: e.labelAt.x + w / 2,
                      t: e.labelAt.y - LABEL_H / 2, b: e.labelAt.y + LABEL_H / 2 };
        for (const n of layout.nodes) {
          const hit = box.l < n.x + n.w && n.x < box.r && box.t < n.y + n.h && n.y < box.b;
          expect(hit, `${e.from}→${e.to} label over ${n.id}`).toBe(false);
        }
      }
    }
  });
});
