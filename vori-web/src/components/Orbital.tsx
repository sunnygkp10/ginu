/**
 * The living mark, ALT A — the orbital instrument (home brief 10r §4).
 *
 * One SVG, built to grow: landing, idle and busy are the same object at
 * three moments. Nucleus (the face in a solid ring) inside a 24-tick dial
 * ring, then three dotted orbits. One node per LIVE task from the same
 * slice the board reads; orbit = state distance — running PREFERS the
 * inner ring, blocked PREFERS the middle (its accent arc: closer, it
 * wants you). Only LIVE tasks: the outer orbit stays empty of history —
 * finished and failed records are the board's, not the instrument's.
 * Ring is a preference, not a rule: a ring is
 * "crowded" once its nodes would sit closer than 45° apart (8 per ring —
 * see MIN_GAP_DEG), and a node past that line prefers the next ring OUT
 * over its own state's ring, never in. State is carried by the node's
 * COLOUR — but colour is never the only channel: every node on the orbit
 * also carries a small state glyph (ring/wedge/dot/cross) shown in the
 * tooltip instead of the tag box, so the instrument reads without colour
 * too. Ring/angle assignment is a pure function of the live record set
 * (sorted by label throughout), so it never depends on hover, render
 * order or randomness — a node moves only when the population of a ring
 * it could occupy actually changes, and when it does, position eases
 * across `--dur-swap` (`useNodePositions`) rather than snapping.
 * Each task: an arc segment (±16°) on its orbit, a hairline spoke, a node
 * with its ROLE icon (lucide, 1.5) and a mono label at the `body` type
 * role, anchored outward (left half end-anchored, right half
 * start-anchored — no collisions). The label does NOT zoom with the
 * diagram — it is type, drawn at real pixels — so how big it reads is
 * set entirely by how far the instrument is scaled around it; that is
 * what MARK_BREATH governs, and it is the whole of the proportion fix.
 * Colours: running --thinking · blocked --accent · finished-unseen --ok
 * · failed dim --error. Change renders only on slice events plus the
 * position ease above: no other ambient motion — the nucleus face blink
 * that exists everywhere is the only continuous one — plus the halo, a
 * glow emitting from the nucleus into the background, which is a METER:
 * it breathes only with real amplitude (the user's voice, vori's voice, a slow
 * swell while thinking) and takes the state's colour.
 * ONE card per node, always open (collapses the
 * old two-card split, where the full hover card was unreachable: it sat
 * far enough off the node, with pointer-events off, that a cursor moving
 * toward it lost hover before arriving). Collapsed it's two lines —
 * title, state + elapsed; hovering (or clicking) THE CARD ITSELF grows
 * it in place to the full read — role tag, task, a blocked node's
 * question, dirty-file count, the click affordance — so there is no gap
 * between the hover target and the thing that responds to it. Growth is
 * a resize on the enter/exit duration pair, never a snap; it overlays
 * neighbouring cards rather than shoving them, because every card's
 * anchor position is computed from its COLLAPSED size only. Only one
 * card is expanded at a time. Clicking it, at either size, opens the
 * task popup on the board (`/tasks?task=`). Accent stays needs-you only.
 * Below the `md` breakpoint this is desktop-only: a phone shows no card until
 * a node is tapped — the ring itself carries state via a StateGlyph at the
 * head of each node's label, shared with the card's own state line. A tap
 * opens that one node's card already expanded, anchored above/below it instead
 * of beside it (a phone has no room to the side); tapping it again opens the task
 * popup, tapping another node swaps, tapping empty space closes it.
 * ...and on a phone the node's tag box is that glyph plus the ROLE ICON,
 * with no role word: the word is the one thing in
 * the box the icon already says — Wrench is "specialist", Compass is
 * "lead" — and all it adds on its own is the disambiguating ordinal,
 * which names nothing a person can act on (the thing that identifies a
 * node is its title, and that has always needed a tap). It was costing
 * two thirds of the half-width, which starved the rings to a 57px radius
 * against desktop's 278 and put three label pairs on top of each other
 * at ten tasks (48 at thirty). Both channels survive the cut — state as
 * a shape, role as an icon — so a phone node is a legible object, not a
 * coloured dot.
 */

import { Bot, Check, Code2, Compass, Route, Search, Wrench } from 'lucide-react';
import { EmptyLine } from './EmptyState';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { AgentRecord, IdeTab } from 'vori-types';
import { useIsDesktop } from '../app/useBreakpoint';
import { typeSize } from '../app/type';
import { connection } from '../connection/connection';
import {
  DOCK_R, SATELLITE_R, dockLayout, extras, folderUri, openEditor, satelliteState, tabLine, tabUri,
  type DockNode,
} from '../ide/dock';
import { useLive } from '../store/live';
import { Face, stateColorVar, type DisplayActivity } from './Face';
import { RAISED_SURFACE, RaisedNotch } from './RaisedSurface';
import { StateGlyph } from './StateGlyph';
import { useDisplayActivity } from './useDisplayActivity';
import { ICON } from './icons'
import { prefersReducedMotion } from '../app/reducedMotion';

/** ms from a duration token on :root, read once — the loop's time
 *  constants come from the stylesheet, never from a number in code */
function tokenMs(name: string, fallback: number): number {
  try {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    if (v.endsWith('ms')) return parseFloat(v);
    if (v.endsWith('s')) return parseFloat(v) * 1000;
  } catch { /* no DOM */ }
  return fallback;
}

function reducedMotion(): boolean {
  return prefersReducedMotion();
}

/**
 * The halo (the user's ask): colour emitting from vori and mixing
 * into the background — a radial gradient centred on the nucleus that
 * fades to nothing, whose reach and brightness breathe with the real
 * amplitude (the user's voice while listening or hearing, vori's while
 * speaking, a slow swell while thinking) and whose colour is the state's.
 * It is a METER, not decoration: with no signal it is a faint, still
 * glow; it never reaches past the workers' orbit; and it follows the
 * level on the meter tokens (index.css: --dur-meter-attack / -release /
 * -swell), a quick attack and a slow release so it grows and lets go
 * like sound rather than flickering. Under reduced motion the reach is
 * frozen at rest and only the colour and brightness follow the level.
 */
function Halo({ cx, cy, base, cap, maxReach }: { cx: number; cy: number; base: number; cap: number; maxReach: number }) {
  const activity = useDisplayActivity();
  const level = useLive((s) => s.level);
  const [, tick] = useState(0);
  const amp = useRef(0);
  const swell = useRef(0);
  const tokens = useMemo(() => ({
    attack: tokenMs('--dur-meter-attack', 180),
    release: tokenMs('--dur-meter-release', 700),
    swell: tokenMs('--dur-meter-swell', 3200),
    reduced: reducedMotion(),
  }), []);
  // the level stream reads ~0.1–0.3 for normal speech: scaled so a
  // normal voice fills the glow's range, a shout saturates it
  const raw = activity === 'speaking' ? (level?.out ?? 0)
    : activity === 'hearing' || activity === 'listening' ? (level?.in ?? 0)
    : activity === 'thinking' || activity === 'tool' ? 0.35 : 0;
  const target = Math.min(1, raw * 3.2);
  const slow = activity === 'thinking' || activity === 'tool';
  const moving = slow || target > 0.005 || amp.current > 0.005;
  useEffect(() => {
    if (!moving) return;
    let raf = 0;
    let last = performance.now();
    const step = (now: number) => {
      const dt = Math.min(0.1, (now - last) / 1000);
      last = now;
      // thinking: a slow breath around the target; voice: follow the level
      const goal = slow ? target * (0.5 + 0.5 * Math.sin(swell.current)) : target;
      swell.current += (dt * 2 * Math.PI * 1000) / tokens.swell;
      // exponential approach; the token is the 95% settle time, so the
      // time constant is a third of it
      const settle = goal > amp.current ? tokens.attack : tokens.release;
      const k = 1 - Math.exp(-(dt * 1000) / (settle / 3));
      amp.current += (goal - amp.current) * k;
      tick((x) => x + 1);
      raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [moving, target, slow, tokens]);
  const a = Math.min(1, amp.current);
  const color = stateColorVar(activity === 'muted' ? 'listening' : activity);
  // twice the earlier size, and a long, gradual tail: the
  // BODY of the glow stays inside the workers' orbit — the last three
  // stops are the faint tail that carries the colour on past it without
  // ever sitting over a node at more than a few percent
  // two radii: the BODY — where the colour visibly sits — is
  // unchanged in size; the TAIL past it is where the extra length lives,
  // a long, gradual fade from a few percent to nothing
  const rest = base + 28;
  const rawFull = tokens.reduced ? rest : rest + a * Math.max(0, cap - rest);
  // never draw past the framed area (the viewBox half-extent, `maxReach`):
  // the frame now zooms to the occupied rings, not a fixed three-ring
  // box, so a fixed cap/tail budget that assumed room out to the middle
  // ring routinely overshot a tight frame (a single inner-ring node) —
  // clamp both ends and rederive `body` from the clamped `full` so
  // base < body < full <= tail always holds
  const full = Math.min(rawFull, maxReach);
  const tail = Math.min(full + 70 + a * 30, maxReach);
  // the fade starts 40% earlier: the body is 60% of what it
  // was, the tail takes the rest, the outer edge stays where it is
  const body = base + (full - base) * 0.6;
  const inner = 0.34 + a * 0.5;                 // how bright at the rim
  const at = (r: number) => Math.min(0.999, r / tail);   // absolute radius → offset
  const span = body - base;
  return (
    <g style={{ pointerEvents: 'none' }}>
      <defs>
        <radialGradient id="vori-halo" cx={cx} cy={cy} r={tail} gradientUnits="userSpaceOnUse">
          <stop offset={at(base)} stopColor={color} stopOpacity={inner} />
          <stop offset={at(base + span * 0.25)} stopColor={color} stopOpacity={inner * 0.6} />
          <stop offset={at(base + span * 0.6)} stopColor={color} stopOpacity={inner * 0.28} />
          <stop offset={at(body)} stopColor={color} stopOpacity={inner * 0.1} />
          <stop offset={at(body + (tail - body) * 0.45)} stopColor={color} stopOpacity={inner * 0.035} />
          <stop offset="1" stopColor={color} stopOpacity={0} />
        </radialGradient>
      </defs>
      <circle cx={cx} cy={cy} r={tail} fill="url(#vori-halo)" />
    </g>
  );
}

/** the face every other glyph is centred by: the resting one. */
const FACE_REST = '◉‿◉';

/**
 * The face, with its INK centred on the nucleus rather than its text box.
 * Centring the box is not centring the face: the glyphs are geometric shapes
 * and an undertie out of a fallback font, and their ink hangs low in the
 * line — measured at 1440 (scripts/verify-sphere-states.mjs, pixels
 * differenced with and without the face) the resting face sat 5.1px below
 * the centre of a 37px-radius disc and its eyes 2.75px below, which is the
 * low-sitting eyes. Level on the other axis.
 *
 * So the ink is measured — canvas `measureText` gives its extent about the
 * baseline, a zero-size inline-block sitting on the baseline says where
 * that is in the box — and the line is shifted by the difference. Measured,
 * not a constant, because which font supplies these glyphs is the
 * platform's choice and each one hangs them differently.
 *
 * ONE offset, taken from the resting face, for every state: the eyes of all
 * the faces share a row, so the face holds still through a blink and a
 * state change instead of re-centring each glyph and hopping. The resting
 * face's ink box lands on the centre, which puts the eyes a little above it
 * and the mouth below — where a face has them. No canvas (tests, an old
 * WebView): no shift, the box-centred face of before.
 */
function NucleusFace({ activity, px }: { activity: DisplayActivity; px: number }) {
  const line = useRef<HTMLSpanElement>(null);
  const baseline = useRef<HTMLElement>(null);
  const [shift, setShift] = useState({ x: 0, y: 0 });
  useLayoutEffect(() => {
    let live = true;
    const measure = () => {
      const el = line.current, probe = baseline.current;
      const glyph = el?.firstElementChild;
      if (!live || !el || !probe || !glyph) return;
      let m: TextMetrics;
      try {
        const ctx = document.createElement('canvas').getContext('2d');
        if (!ctx) return;
        const cs = getComputedStyle(glyph);
        ctx.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
        m = ctx.measureText(FACE_REST);
      } catch { return; }
      const asc = m.actualBoundingBoxAscent, desc = m.actualBoundingBoxDescent;
      if (![asc, desc, m.actualBoundingBoxLeft, m.actualBoundingBoxRight].every(Number.isFinite)) return;
      // layout offsets, not client rects: unmoved by the shift itself
      const inkY = probe.offsetTop + (desc - asc) / 2;
      const inkX = (m.actualBoundingBoxRight - m.actualBoundingBoxLeft) / 2;
      const x = el.offsetWidth / 2 - inkX, y = el.offsetHeight / 2 - inkY;
      setShift((s) => (Math.abs(s.x - x) < 0.05 && Math.abs(s.y - y) < 0.05 ? s : { x, y }));
    };
    measure();
    // the fallback font may land after first paint
    void document.fonts?.ready.then(measure);
    return () => { live = false; };
  }, [px]);
  return (
    <span ref={line} className="relative inline-block whitespace-nowrap leading-none"
          style={{ transform: `translate(${shift.x.toFixed(2)}px, ${shift.y.toFixed(2)}px)` }}>
      <Face activity={activity} px={px} bold />
      <i ref={baseline} aria-hidden className="inline-block" style={{ width: 0, height: 0 }} />
    </span>
  );
}

type Ring = 'inner' | 'middle' | 'outer';

interface Node {
  r: AgentRecord;
  ring: Ring;
  color: string;
  angle: number;       // degrees, 0 = right, clockwise
  state: 'running' | 'blocked' | 'unseen' | 'failed';
  /** the role word, numbered when the same role is out more than once:
   *  "specialist 1", "specialist 2" — stable by label */
  tag: string;
}

const RING_R: Record<Ring, number> = { inner: 84, middle: 104, outer: 124 };
const RING_ORDER: Ring[] = ['inner', 'middle', 'outer'];
/** the centre assembly — the tick dial and the nucleus the face sits in.
 *  Cut 30% earlier the same day (40/24 -> 28/17) and then put
 *  back and doubled past that, same day, on the user's second look at the landed
 *  result: "the nucleus is too small, at least double it" — the cut had
 *  overshot. They move TOGETHER because the dial is the nucleus's own
 *  ring, not an orbit — shrinking or growing the disc alone while leaving
 *  the ticks where they were just reads as a mismatched face in an
 *  unchanged frame. DIAL_R/NUCLEUS_R ≈ 1.65 throughout, so the dial keeps
 *  reading as a ring around the face rather than swallowing or floating
 *  off it — that ratio is what to preserve if either number moves again,
 *  not either number alone.
 *
 *  Naively doubling NUCLEUS_R (and DIAL_R with it) does NOT double what
 *  lands on screen: the frame zooms to whichever ring is actually
 *  occupied (`used`, below) via `used / (used + MARK_BREATH)`, and a
 *  running task — the common case — sits on RING_R.inner, so it is
 *  INNER's radius that sets the zoom, not outer's. A bigger dial's tall
 *  ticks (DIAL_R + 5) need inner pushed out to clear them, and pushing
 *  inner out is exactly the thing that eats back into the zoom the
 *  bigger nucleus was trying to gain — the two moves fight each other.
 *  34/56 with inner merely nudged out (to the minimum clearing the
 *  ticks) measured at only ~1.8x on screen, short of "at least double".
 *  40/66 (still the same ~1.65 ratio) is the number that clears the
 *  ticks with inner at 84 AND still measures ≥2x on screen — verified by
 *  rendering both against the same live task and comparing the nucleus
 *  circle's actual `getBoundingClientRect()`, not by the viewBox numbers
 *  alone. middle/outer keep the same ~20-unit spacing this leaves. */
const DIAL_R = 66;
const NUCLEUS_R = 40;

/** a node's home ring, by state — unchanged meaning (state distance:
 *  running closest, blocked pulled in, everything else furthest), but
 *  now a PREFERENCE rather than a placement rule. */
const HOME_RING: Record<Node['state'], Ring> = {
  running: 'inner', blocked: 'middle', unseen: 'outer', failed: 'outer',
};
/** crowded = nodes on that ring would sit closer than this. Every node's
 *  always-open card is now the small collapsed size (title + state,
 *  ~40 viewBox units tall) rather than the old six-card ceiling driven
 *  by a full-size hover card fighting for room — so the ring itself can
 *  run tighter before it prefers to spill. 45° lands on 8 per ring, the
 *  same "eight" the rack threshold already uses (Appearance.tsx). */
const MIN_GAP_DEG = 45;
const RING_CAPACITY = Math.floor(360 / MIN_GAP_DEG);

/** LIVE tasks only — the ones with a process: running on the inner
 *  orbit, blocked on the middle. Finished and failed records belong to
 *  the board and the archive, not to the instrument (the outer orbit filled
 *  with history and read as noise). */
function ringOf(r: AgentRecord): Node['state'] | null {
  // a VS Code tab is a conversation, not a lane: it lives on the dock
  // (`ide/dock.ts`) and never takes a ring slot or moves one
  if (r.kind === 'ide') return null;
  if (r.status === 'blocked') return 'blocked';
  if (r.status === 'spawned' || r.status === 'running') return 'running';
  return null;
}

function roleIcon(role: string) {
  switch (role) {
    case 'specialist': return Wrench;
    case 'reviewer': return Check;
    case 'lead': return Compass;
    case 'analyst': return Search;
    case 'planner': return Route;
    default: return Bot;
  }
}

function pt(angle: number, radius: number, cx: number, cy: number) {
  const a = (angle * Math.PI) / 180;
  return { x: cx + radius * Math.cos(a), y: cy + radius * Math.sin(a) };
}

function arcPath(cx: number, cy: number, radius: number, from: number, to: number): string {
  const a = pt(from, radius, cx, cy);
  const b = pt(to, radius, cx, cy);
  return `M ${a.x.toFixed(2)} ${a.y.toFixed(2)} A ${radius} ${radius} 0 0 1 ${b.x.toFixed(2)} ${b.y.toFixed(2)}`;
}

function ago(ts?: number): string {
  if (!ts) return '';
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  return `${Math.floor(s / 3600)}h`;
}

/** state word + elapsed, shared by the card's collapsed and expanded content */
function stateWord(n: Node): string {
  const r = n.r;
  return n.state === 'running' ? `running ${ago(r.spawned_at)}`
    : n.state === 'blocked' ? `blocked ${ago(r.blocked_since || r.updated_at)}`
    : n.state === 'unseen' ? `finished ${ago(r.updated_at)} · unseen` : `failed ${ago(r.updated_at)}`;
}

/** the tag box's fixed geometry, in real CSS pixels — shared by the orbit
 *  render and the always-open card placement. Pixels, not viewBox units,
 *  because the label is type: it must read at the same size whether the
 *  instrument is zoomed tight (one node) or wide (three rings), so it is
 *  computed in screen space and only converted into the instrument's own
 *  user units at the point of drawing (`u()`), the same trick already
 *  used for stroke widths. GLYPH_PX/GLYPH_GAP_PX are the state glyph
 *  sitting at the head of the label text —
 *  on a phone, where the card no longer shows by default, this is the
 *  only place state's second channel (StateGlyph) reads at all. */
const TAG_PAD_PX = 5, TAG_ICON_PX = 11, ICON_TEXT_GAP_PX = 4, GLYPH_PX = 8, GLYPH_GAP_PX = 4;
/** the phone node's invisible tap target, in real CSS pixels — see the
 *  rect in the node render for why it is these numbers and not 44×44. */
const TAP_W_PX = 44, TAP_H_PX = 28;
/** idle draws no tags at all — nothing to clear — so its margin is just
 *  breathing room, not a label reservation. Framing still widens to
 *  RING_R.outer while idle (unchanged: "arriving and idling rhyme"), so
 *  the dial itself doesn't jump size when the first task lands; only the
 *  margin around it, which no longer pretends a label is there, shrinks. */
const IDLE_MARGIN_PX = 16;

/** the node's tag box width in real pixels — shared by the orbit render,
 *  the always-open card placement (which has to clear it), and the
 *  instrument's own framing (the margin reserved outside the rings).
 *  fsPx is the live `text-label` role size (§ type ramp), measured once
 *  per mount so the box always matches what actually gets drawn.
 *  glyphPx is 0 on desktop (no glyph shown) or GLYPH_PX + GLYPH_GAP_PX on
 *  phone. */
function tagBoxWidthPx(tag: string, fsPx: number, glyphPx: number = 0): number {
  return TAG_PAD_PX + glyphPx + TAG_ICON_PX + ICON_TEXT_GAP_PX + tag.length * fsPx * 0.62 + TAG_PAD_PX;
}

/** the label margin may never take more than this share of the box's
 *  half-width. The margin is a fixed number of PIXELS (see the framing
 *  block below) — deliberately, so type never zooms — but a fixed pixel
 *  reservation subtracted from a half-width that isn't fixed scales the
 *  wrong way: the narrower the surface, the larger a share of it the
 *  labels take, until the rings are what's left over rather than the
 *  subject. Past this line the WORDS give way rather than the rings, and
 *  the box falls back to the icon — the phone's own answer (see the
 *  header), reached from the other direction. A desktop gets there too:
 *  Home's divider dragged over toward the conversation leaves the
 *  overview under 400px, where a 105px label is more than a third of the
 *  half-width.
 *
 *  All the words go together, and none of them is ever cut short. The
 *  role vocabulary shares long prefixes — "specialist 1" and
 *  "specialist 2" both elide to "special…" — so a truncated ring reads
 *  as several identical stubs: noisier than the role icon beside it and
 *  no more informative. */
const MARGIN_CAP = 0.4;

/** the breathing ring outside the outermost occupied orbit, in the
 *  DIAGRAM's own units — so it grows with the zoom, which is the whole
 *  point of it (the user's report : "the main circle looks too big, the nodes
 *  and cards have become very small, the orbit doesn't fill the mark side
 *  properly, the proportion is off").
 *  Everything drawn BESIDE the rings — the role word, the always-open
 *  card — is real type at a real pixel size and does not zoom. So the
 *  further the instrument zooms in, the more of its own scale it has to
 *  leave as air, or the fixed-size things around it read as small and
 *  fall off the panel. A pixel reservation cannot express that: subtract
 *  a constant number of pixels and the rings simply take the rest, which
 *  is how one running task ended up as a 588px orbit with a 228px
 *  nucleus and a 15px label. A share of the diagram can, and this is the
 *  same 84 units the pre-mobile framing reserved (05b86bc), kept because
 *  it measurably reproduces the composition the user had then: at 1440 the
 *  orbit goes 588 -> 325px and every card lands inside the panel.
 *
 *  DESKTOP ONLY, and that is not an exception — below md there is no
 *  role word and no card beside the node (it opens above/below, on tap),
 *  so there is nothing out there to breathe for. The phone keeps filling
 *  its box exactly as the mobile work left it (9d2b553). */
const MARK_BREATH = 84;

/** slides a box of `size` back inside the framed area (`centre ± half`)
 *  without resizing it — for the phone's tap target, which is wider than
 *  the tag it sits on and so hangs past the frame on the outermost node
 *  of a tight zoom (measured 8px at 390 with three tasks). The part
 *  outside the panel is unreachable by a thumb, so an unclamped target
 *  is not 44px wide where it matters; same rule as the rings and the
 *  halo (ca9b740) — nothing is drawn past the framed area. */
function clampToFrame(v: number, size: number, centre: number, half: number): number {
  return Math.min(Math.max(v, centre - half), centre + half - size);
}

/** the angular half-distance from `angle` to the nearest of `occupied`,
 *  circle-wrapped (0–180°) — how much room a candidate placement has. */
function clearance(angle: number, occupied: number[]): number {
  let min = 180;
  for (const o of occupied) {
    const d = Math.abs((((angle - o + 180) % 360) + 360) % 360 - 180);
    if (d < min) min = d;
  }
  return min;
}

/** the start angle for `count` items evenly spaced `step` apart (from
 *  `base`) that sits them as far as possible from angles a ring further
 *  in already occupies — the general form of "bisect the inner ring's
 *  gaps". A fixed half-step offset (what this used to be) only bisects
 *  cleanly when the two rings' item counts are simply related (e.g. the
 *  outer ring has half as many); with four inner items and one outer one,
 *  a constant offset can land the outer item right next to an inner one
 *  instead of between two of them. There's
 *  no closed form for the general case — one degree of freedom (the
 *  start angle) has to satisfy an arbitrary set of forbidden angles — so
 *  this samples every candidate start within one step (the pattern
 *  repeats every `step`) and keeps the one whose worst-placed item is
 *  furthest from the nearest occupied angle. `occupied` is small (at most
 *  a couple of rings' worth) and the sample grid is fine but bounded, so
 *  this is cheap and only runs when the live set actually changes. No
 *  occupied angles yet (this is the first ring in use) returns `base`
 *  untouched, so a single node still sits up-right at −60° rather than
 *  drifting to an arbitrary offset. */
function bisectStart(base: number, step: number, count: number, occupied: number[]): number {
  if (count === 0 || occupied.length === 0) return base;
  const SAMPLES = 180;
  let best = 0, bestClearance = -1;
  for (let s = 0; s < SAMPLES; s++) {
    const offset = (s / SAMPLES) * step;
    let worst = 180;
    for (let i = 0; i < count; i++) {
      const c = clearance(base + offset + i * step, occupied);
      if (c < worst) worst = c;
    }
    if (worst > bestClearance) { bestClearance = worst; best = offset; }
  }
  return base + best;
}

/** lay the live tasks onto the rings: stable order (by label) throughout,
 *  spread evenly per ring so two nodes never overlap, the first slot at
 *  −60° so a single node sits up-right rather than dead level with the
 *  label. A ring beyond the first in use bisects the gaps every INNER
 *  ring already left (`bisectStart`) instead of aligning radially with
 *  them, so a second or third orbit reads as interleaved rather than as
 *  items stacked on top of the ones already there.
 *
 *  Ring assignment is a pure function of the current live set: each ring
 *  seats its OWN home members first, up to RING_CAPACITY, in label order
 *  — so a state's own nodes are never bumped from their preferred ring
 *  by another state's overflow. Whatever doesn't fit carries to the next
 *  ring OUT and only fills that ring's leftover room, sorted by label
 *  again. The outer ring has nowhere further to send its own overflow,
 *  so past capacity there it just packs tighter — the answer to "what
 *  happens when every ring is crowded". Because a ring's membership
 *  depends only on its own home group plus overflow carried from rings
 *  INSIDE it, a change to one state's population can only reshuffle
 *  rings at or beyond its home ring — a middle-ring change never moves
 *  an inner-ring node. */
export function layout(records: AgentRecord[]): Node[] {
  const live = records
    .map((r) => ({ r, state: ringOf(r) }))
    .filter((x): x is { r: AgentRecord; state: Node['state'] } => x.state !== null)
    .sort((a, b) => a.r.label.localeCompare(b.r.label));
  const byHome: Record<Ring, typeof live> = { inner: [], middle: [], outer: [] };
  for (const x of live) byHome[HOME_RING[x.state]].push(x);

  const seated: Record<Ring, typeof live> = { inner: [], middle: [], outer: [] };
  let carry: typeof live = [];
  for (const ring of RING_ORDER) {
    const home = byHome[ring];
    const seatedHome = home.slice(0, RING_CAPACITY);
    const homeOverflow = home.slice(RING_CAPACITY);
    const room = Math.max(0, RING_CAPACITY - seatedHome.length);
    const seatedCarry = carry.slice(0, room);
    const carryOverflow = carry.slice(room);
    seated[ring] = [...seatedHome, ...seatedCarry];
    carry = [...homeOverflow, ...carryOverflow];
  }
  seated.outer.push(...carry); // nowhere left to spill — stays, over capacity

  const out: Node[] = [];
  const occupied: number[] = [];
  RING_ORDER.forEach((ring) => {
    const items = seated[ring].slice().sort((a, b) => a.r.label.localeCompare(b.r.label));
    const step = 360 / Math.max(items.length, 1);
    const start = bisectStart(-60, step, items.length, occupied);
    items.forEach((x, i) => {
      const angle = start + i * step;
      occupied.push(angle);
      out.push({
        r: x.r, ring, state: x.state, angle,
        color: x.state === 'running' ? 'var(--thinking)'
          : x.state === 'blocked' ? 'var(--accent-text)'
          : x.state === 'unseen' ? 'var(--ok)' : 'var(--error)',
        tag: '',
      });
    });
  });
  // two of a kind get numbers: the number is by label order,
  // so a specialist keeps its number while the other one is out
  const roleOf = (n: Node) => n.r.role || n.r.executor || 'assistant';
  const counts = new Map<string, number>();
  for (const n of out) counts.set(roleOf(n), (counts.get(roleOf(n)) ?? 0) + 1);
  const seen = new Map<string, number>();
  for (const n of [...out].sort((a, b) => a.r.label.localeCompare(b.r.label))) {
    const role = roleOf(n);
    if ((counts.get(role) ?? 0) > 1) {
      const i = (seen.get(role) ?? 0) + 1;
      seen.set(role, i);
      n.tag = `${role} ${i}`;
    } else {
      n.tag = role;
    }
  }
  return out;
}

type Pos = { r: number; a: number };

/** each node eases from its previous (ring, angle) to the new one over
 *  --dur-swap — the file's move token — instead of snapping; spillover
 *  changes a node's ring live, and a jump would read as jitter on an
 *  instrument that re-renders on every slice event. A label's FIRST
 *  appearance seeds straight at its target, so nothing flies in from the
 *  nucleus — only an already-present node's slot changing animates.
 *  Reduced motion: positions snap to target, no easing. */
function useNodePositions(nodes: Node[]): Map<string, Pos> {
  const pos = useRef<Map<string, Pos>>(new Map());
  const target = useRef<Map<string, Pos>>(new Map());
  const [, tick] = useState(0);
  const dur = useMemo(() => tokenMs('--dur-swap', 140), []);
  const reduced = useMemo(reducedMotion, []);

  const liveLabels = new Set<string>();
  for (const n of nodes) {
    const t = { r: RING_R[n.ring], a: n.angle };
    target.current.set(n.r.label, t);
    liveLabels.add(n.r.label);
    if (!pos.current.has(n.r.label)) pos.current.set(n.r.label, t);
  }
  for (const key of Array.from(pos.current.keys())) {
    if (!liveLabels.has(key)) { pos.current.delete(key); target.current.delete(key); }
  }
  if (reduced) {
    for (const [key, t] of target.current) pos.current.set(key, t);
  }

  useEffect(() => {
    if (reduced) return;
    let raf = 0;
    let last = performance.now();
    const step = (now: number) => {
      const dt = Math.min(0.1, (now - last) / 1000);
      last = now;
      const k = 1 - Math.exp(-(dt * 1000) / (dur / 3));
      let moving = false;
      for (const [key, t] of target.current) {
        const cur = pos.current.get(key);
        if (!cur) continue;
        // the short way round the circle, so a node never sweeps the
        // long arc when its angle wraps past 0/360
        const da = (((t.a - cur.a) % 360) + 540) % 360 - 180;
        const nr = cur.r + (t.r - cur.r) * k;
        const na = cur.a + da * k;
        if (Math.abs(t.r - nr) > 0.05 || Math.abs(da) > 0.05) moving = true;
        pos.current.set(key, { r: nr, a: na });
      }
      if (moving) { tick((x) => x + 1); raf = requestAnimationFrame(step); }
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [nodes, dur, reduced]);

  return pos.current;
}

const NO_TABS: Record<string, IdeTab> = {};
const BOARD = '/tasks';

export function Orbital({ records, bare, onOpen, ide = NO_TABS }: {
  records: AgentRecord[];
  /** the `ide` slice's tabs: a connected folder gets a dock node and its
   *  open tabs satellites. Absent from an older host: nothing is drawn. */
  ide?: Record<string, IdeTab>;
  /** the landing/idle image: rings only, no nodes even if the slice has some */
  bare?: boolean;
  /** a node was clicked — the host opens the task popup in place */
  onOpen?: (label: string) => void;
}) {
  const navigate = useNavigate();
  const open = (label: string) => onOpen ? onOpen(label) : navigate(`/tasks?task=${encodeURIComponent(label)}`);
  const activity = useDisplayActivity();
  const isDesktop = useIsDesktop();
  const [hover, setHover] = useState<string | null>(null);
  // touch has no hover: a first tap expands a node/card in place (reusing
  // the same `hover` state desktop's mouseenter drives), a second tap on
  // the same one opens it, and a tap anywhere else collapses it — the
  // container's own onClick handles "elsewhere" since node/card taps stop
  // propagation before it can see them
  const activate = (label: string) => {
    if (!isDesktop) {
      if (hover === label) open(label); else setHover(label);
      return;
    }
    open(label);
  };
  const nodes = useMemo(() => (bare ? [] : layout(records)), [records, bare]);
  const dock = useMemo(() => (bare ? [] : dockLayout(ide)), [ide, bare]);
  const updatedAt = useMemo(() => {
    const m = new Map<string, number>();
    for (const r of records) if (r.kind === 'ide' && r.updated_at) m.set(r.label, r.updated_at);
    return m;
  }, [records]);
  const [dockHover, setDockHover] = useState<string | null>(null);
  const bringForward = (uri: string) => { void openEditor(uri).catch(() => { /* the OS declined */ }); };
  const positions = useNodePositions(nodes);
  const posOf = (n: Node) => positions.get(n.r.label) ?? { r: RING_R[n.ring], a: n.angle };
  const cx = 150, cy = 150;

  // the label's real pixel size, measured once the same way `tokenMs`
  // above reads a duration off the stylesheet: a custom property is a
  // calc() token stream, not a length, until something forces it onto a
  // real element. This is the one thing in the instrument that must NOT
  // zoom with it, so it is read once here and only ever converted the
  // other way (`u()`, below) at draw time.
  // The role is `subhead`, not `label` (the user's report: "the agent
  // types, make them readable, they contain information, it's not just
  // for the showcase"), bumped one further step from `body` the same day
  // ("still too small") — one named role up the ramp, the legal way to
  // read ~12.5% bigger (--type-ratio) without ever writing a font size.
  // A role, never a size, so it still moves with --type-scale. `label` is
  // the right role for a chip in a dense list; this is the only text the
  // mark carries and it is read at a glance from across a desk, against a
  // diagram rather than beside other words, so it gets the reading size.
  const tagFsPx = useMemo(() => typeSize('subhead'), []);
  const tagHPx = Math.ceil(tagFsPx * 1.3);     // clears ascender+descender beside the icon

  // Frame what is running: the viewBox frames the
  // outermost OCCUPIED orbit plus the room around it, so one agent on the
  // inner orbit fills the area and each further ring in use zooms the
  // whole instrument out — everything always in view. Idle frames all
  // three rings, so arriving and idling rhyme. How much room that is, and
  // therefore how large the whole thing is drawn, is the two margins plus
  // MARK_BREATH below.
  const box = useRef<HTMLDivElement>(null);
  const [dims, setDims] = useState({ w: 300, h: 300 });
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => {
      const { width, height } = e.contentRect;
      setDims({ w: Math.max(1, width), h: Math.max(1, height) });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const used = nodes.length === 0 ? RING_R.outer
    : Math.max(...nodes.map((n) => RING_R[n.ring]));
  // the dock sits past the outermost ring, so the frame has to reach it —
  // but the lane rings drawn (and where they sit) are decided by the lanes
  // alone: with a dock the three rings all draw, as they do idle
  const frame = dock.length === 0 ? used : DOCK_R + SATELLITE_R + 8;
  const ringLimit = dock.length === 0 ? used : Math.max(used, RING_R.outer);
  // the label margin is a constant NUMBER OF PIXELS — exactly as wide as
  // the longest tag actually on screen needs to clear the frame, not a
  // viewBox constant — so it never competes with the geometry for `px`:
  // a bigger box grows the rings, never the type sitting past them.
  // Solved directly for `px` (rather than choosing a viewBox margin and
  // letting the browser's own scale fall out of it) because the margin
  // and the radii it sits next to are now in different units.
  // Two things about that margin, both measured wrong before:
  //
  //  · it is capped at MARGIN_CAP of the half-width, and the WORDS are
  //    what give way when the cap bites, not the rings. A pixel
  //    reservation that never scales is right in the sense that type must
  //    not zoom, and wrong in the sense that on a narrow surface it ends
  //    up owning most of it.
  //  · it applies to the HORIZONTAL axis only. A tag is anchored outward
  //    along the radius, so it sticks out sideways by its width but only
  //    ever by half its line height up and down. Framing on
  //    `min(w, h)` — one square margin on both axes — spent a label's
  //    worth of width on the vertical axis, which needs a fraction of it,
  //    and let a short wide pane size the instrument off its height.
  //
  // The viewBox is therefore the container itself in user units, not a
  // square inside it: same aspect as the element, so `preserveAspectRatio`
  // has nothing to letterbox and the drawn scale IS `px`.
  //
  // ...and a pixel margin ALONE is not enough on a desktop, which is what
  // MARK_BREATH is for: with nothing but a fixed reservation subtracted,
  // `used * px` is whatever is left of the half-side, so the frame is
  // exactly proportional to `used` and the zoom runs unchecked. Measured
  // on a 769x766 mark side, three running tasks (all on the inner orbit):
  // a 588px orbit with a 228px nucleus inside it and a 15px label beside
  // it, and a third of the cards hanging off the edge of the panel.
  const glyphPx = isDesktop ? 0 : GLYPH_PX + GLYPH_GAP_PX;
  const iconOnlyPx = tagBoxWidthPx('', tagFsPx, glyphPx);
  const widestTagPx = nodes.length === 0 ? 0
    : Math.max(...nodes.map((n) => tagBoxWidthPx(n.tag, tagFsPx, glyphPx)));
  // below md the word is dropped outright, cap or no cap — see the
  // header; above it, all the words go or none of them do, decided by the
  // widest one, so the ring never reads as a mix of named and unnamed
  const showWords = isDesktop && widestTagPx <= (dims.w / 2) * MARGIN_CAP;
  const drawnTag = (n: Node) => (showWords ? n.tag : '');
  const marginXPx = nodes.length === 0 ? IDLE_MARGIN_PX
    : showWords ? widestTagPx : iconOnlyPx;
  // half a tag box, plus the couple of pixels its own stroke sits outside
  const marginYPx = nodes.length === 0 ? IDLE_MARGIN_PX : tagHPx / 2 + 2;
  // the outermost occupied ring's radius on screen: the breathing share
  // of the shorter side, but never so wide that the furniture outside it
  // has no pixels left (the two margins above). On a phone `breathe` is
  // 1 and this is exactly the fill-the-box rule the mobile work landed.
  const breathe = isDesktop ? frame / (frame + MARK_BREATH) : 1;
  const radiusPx = Math.min(
    (breathe * Math.min(dims.w, dims.h)) / 2,
    dims.w / 2 - marginXPx,
    dims.h / 2 - marginYPx,
  );
  const px = Math.max(0.05, radiusPx / frame);   // pixels per viewBox unit
  const Rx = dims.w / (2 * px);                 // half the framed box, viewBox units
  const Ry = dims.h / (2 * px);
  const zoom = px / (300 / 300);               // relative to the 300-unit base at 300px
  const toPx = (p: { x: number; y: number }) => ({
    x: (p.x - (cx - Rx)) * px, y: (p.y - (cy - Ry)) * px,
  });
  // labels, icons and strokes stay at their pixel size whatever the zoom
  const u = (pxv: number) => pxv / px;

  // ---- the card: one per live node, always open, two sizes -------------
  // Redesign: there used to be two cards — a small
  // always-open one and a separate large hover card. The hover card was
  // unreachable in practice: pointer-events-none, and sitting far enough
  // from the node that moving toward it lost hover before arriving. This
  // is now ONE element that grows in place — the cursor is already on it
  // when it expands, so there's no gap to lose. Collapsed, every card is
  // the same fixed size regardless of state or content; a card's anchor
  // (side, edge, top) is computed from that fixed size ALONE, so
  // expanding one never reflows its neighbours — it just overlays them
  // (z-index) while it grows, and collapses back without anyone else
  // having moved. Only one card is expanded at a time (`hover`, shared
  // with the node's own hover so pointing at either responds the same).
  // CARD_H was 40: py-sm (8+8) plus two text-label lines (~16.2 each) needs
  // ~48px before the border, so the collapsed card was clipping its own
  // bottom padding — the second line's descenders sat flush against the
  // card's edge with nothing left to give. 52 clears both lines with the
  // full padding intact (measured live, browser_evaluate against the
  // rendered rows, same method as the expanded heights below).
  const CARD_W = 132, CARD_H = 52, CARD_GAP = 6, STACK_GAP = 6;
  const EXPANDED_W = 230;
  // expanded height is a sum of the rows actually present — deterministic
  // from the record, not measured from the DOM — so it can be the CSS
  // transition's end value directly
  // measured against the real rendered rows (browser_evaluate, not guessed)
  const EXPANDED_BASE_H = 94;    // role-tag row + title + action row + padding
  const EXPANDED_TASK_H = 48;
  const EXPANDED_QUESTION_H = 48;
  const EXPANDED_DIRTY_H = 20;
  const expandedHeight = (n: Node) => {
    const r = n.r;
    let h = EXPANDED_BASE_H;
    if (r.task) h += EXPANDED_TASK_H;
    if (n.state === 'blocked' && r.question) h += EXPANDED_QUESTION_H;
    if ((r.dirty_files ?? 0) > 0) h += EXPANDED_DIRTY_H;
    return h;
  };
  // below the `md` breakpoint the anchor axis flips from horizontal to
  // vertical: a phone has no room beside a node (the card would overflow
  // left/right) but plenty above and below the
  // dial. Same rule as desktop, just turned 90° — decided once from
  // geometry (`sin` instead of `cos`), never from hover, never a flip.
  const PHONE_PAD = 8;
  const cards = (bare || nodes.length === 0) ? [] : isDesktop ? (() => {
    const items = nodes.map((n) => {
      const { r: Rr, a: angle } = posOf(n);
      const anchor = toPx(pt(angle, Rr, cx, cy));
      // the card always stays on the node's own hemisphere and always
      // grows away from it — it never flips to the opposite side. A flip
      // was tried and reads badly here: for a node only modestly off
      // centre (common once a few nodes are in play and the instrument
      // has zoomed out), the expanded card would swing across the
      // nucleus to the far side. A flip is also decided reactively (by
      // definition — it depends on which side "fits" a size that only
      // exists while hovered), and a reactive anchor breaks: flipping it
      // out from under a stationary cursor strands the pointer outside
      // the new box, firing mouseleave, which un-expands it and puts the
      // anchor back, which re-enters it — an infinite open/close
      // flicker. So the anchor is simply fixed, always, and instead the
      // room available on that one side caps how wide the expansion is
      // allowed to grow (never below the collapsed width).
      const side: 'left' | 'right' = Math.cos((angle * Math.PI) / 180) < 0 ? 'left' : 'right';
      const offset = tagBoxWidthPx(drawnTag(n), tagFsPx, glyphPx) + CARD_GAP;
      const edge = side === 'right' ? anchor.x + offset : anchor.x - offset;
      const room = side === 'right' ? dims.w - edge : edge;
      const expandedW = Math.max(CARD_W, Math.min(EXPANDED_W, room));
      return { mode: 'desktop' as const, n, side, edge, top: anchor.y - CARD_H / 2, expandedW, anchorY: anchor.y };
    });
    // deterministic vertical stack per side, sorted by ideal position so
    // the layout only ever depends on the current (collapsed-sized) node
    // set — never on hover, expand state or render order, so nothing
    // jitters or swaps as tasks update or a neighbour expands
    (['left', 'right'] as const).forEach((side) => {
      let cursor = -Infinity;
      for (const it of items.filter((x) => x.side === side)
                            .sort((a, b) => a.top - b.top || a.n.r.label.localeCompare(b.n.r.label))) {
        it.top = Math.max(it.top, cursor);
        cursor = it.top + CARD_H + STACK_GAP;
      }
    });
    return items;
  })() : (() => {
    // a phone shows no card by default — the
    // rings and nodes get the full space, the state glyph on each node's
    // own tag carries the "what's happening" read without one. A tap
    // opens exactly one card (below, `activate`), so there is never more
    // than one to place — no stacking to resolve, unlike desktop's every-
    // node-always-open set.
    if (!hover) return [];
    const n = nodes.find((x) => x.r.label === hover);
    if (!n) return [];
    const { r: Rr, a: angle } = posOf(n);
    const anchor = toPx(pt(angle, Rr, cx, cy));
    // hemisphere from the node's own angle, exactly like desktop's
    // left/right: `sin` since SVG y grows downward, so a node in the
    // bottom half of the dial gets a card below it, never from hover
    const hemi: 'top' | 'bottom' = Math.sin((angle * Math.PI) / 180) < 0 ? 'top' : 'bottom';
    // clears the tag box's own vertical extent (it's centred on the
    // node, tagHPx tall) instead of its width, which is what a
    // horizontally-anchored card had to clear
    const vOffset = tagHPx / 2 + CARD_GAP;
    const nearY = hemi === 'bottom' ? anchor.y + vOffset : anchor.y - vOffset;
    // horizontal centring, but the fixed anchor edge — computed from the
    // collapsed width only, same principle as desktop's `edge` — is
    // whichever side leaves room to grow toward: a node pinned near the
    // left wall grows right, and vice versa, so `expandedW` never has to
    // shrink back below CARD_W
    const hSide: 'left' | 'right' = anchor.x < dims.w / 2 ? 'right' : 'left';
    const edgeX = hSide === 'right'
      ? Math.min(Math.max(anchor.x - CARD_W / 2, PHONE_PAD), dims.w - PHONE_PAD - CARD_W)
      : Math.min(Math.max(anchor.x + CARD_W / 2, PHONE_PAD + CARD_W), dims.w - PHONE_PAD);
    const room = hSide === 'right' ? dims.w - PHONE_PAD - edgeX : edgeX - PHONE_PAD;
    const expandedW = Math.max(CARD_W, Math.min(EXPANDED_W, room));
    return [{ mode: 'mobile' as const, n, hemi, hSide, edgeX, nearY, expandedW, anchorX: anchor.x }];
  })();

  return (
    <div ref={box} className="relative h-full w-full"
         onClick={() => { if (!isDesktop) setHover(null); }}>
      <svg viewBox={`${cx - Rx} ${cy - Ry} ${2 * Rx} ${2 * Ry}`} width="100%" height="100%"
           preserveAspectRatio="xMidYMid meet" style={{ overflow: 'visible' }}
           aria-label="the living mark">
        {/* three dotted orbits — but only out to the frame: `used` is the
            outermost OCCUPIED ring, and framing zooms to fill it, so a
            ring further out than that has nothing on it and no longer
            has room in the frame either (a single inner-ring node zooms
            tight enough that the middle/outer rings would draw well past
            the visible box). Idle has no occupied ring at all, so `used`
            is RING_R.outer and all three still draw — "arriving and
            idling rhyme" is unaffected. */}
        {(['inner', 'middle', 'outer'] as Ring[]).filter((ring) => RING_R[ring] <= ringLimit).map((ring) => (
          <circle key={ring} cx={cx} cy={cy} r={RING_R[ring]} fill="none"
                  stroke="var(--fg-faint)" strokeOpacity={0.22} strokeWidth={u(1)} strokeDasharray={`${u(1.5)} ${u(4)}`} />
        ))}
        {/* the 24-tick dial */}
        {Array.from({ length: 24 }, (_, i) => {
          const a = pt(i * 15, DIAL_R, cx, cy);
          const b = pt(i * 15, DIAL_R + (i % 6 === 0 ? 5 : 3), cx, cy);
          return <line key={i} x1={a.x} y1={a.y} x2={b.x} y2={b.y}
                       stroke="var(--fg-faint)" strokeOpacity={i % 6 === 0 ? 0.55 : 0.3} strokeWidth={u(1)} />;
        })}
        {/* the halo emits from the nucleus and mixes into the background;
            the nucleus ring is drawn over it */}
        {/* the cap is the middle orbit: the body stays inside the workers',
            the faint tail may carry to the next ring — but never past the
            frame itself (`maxReach`, the viewBox's own half-extent), which
            is what actually bounds it once framing zooms to a single
            occupied ring */}
        <Halo cx={cx} cy={cy} base={NUCLEUS_R} cap={RING_R.middle} maxReach={Math.min(Rx, Ry)} />
        {/* the sphere: an object, not a surface, so it may carry the one
            gradient — lit from the top left. Its stops are the ground it
            sits on made lighter and darker (--sphere-* in themes/), so it
            has no hue of its own to set against the state colour the face
            and the halo wear. Its ring is the orbits' own faint neutral ink
            (an accent ring read as a full pink circle
            in Rose) — between the dotted orbits' strength and the dial's
            major ticks', so it closes the disc without becoming a line of
            colour. Nothing on the sphere is the accent. */}
        <defs>
          <radialGradient id="vori-sphere" cx="0.38" cy="0.3" r="0.85">
            <stop offset="0" style={{ stopColor: 'var(--sphere-top)' }} />
            <stop offset="0.55" style={{ stopColor: 'var(--sphere-mid)' }} />
            <stop offset="1" style={{ stopColor: 'var(--sphere-bottom)' }} />
          </radialGradient>
        </defs>
        <circle data-nucleus cx={cx} cy={cy} r={NUCLEUS_R} fill="url(#vori-sphere)"
                stroke="var(--fg-faint)" strokeOpacity={0.4} strokeWidth={u(1)} />
        {/* arcs + spokes + nodes, one per live task */}
        {nodes.map((n) => {
          const { r: Rr, a: angle } = posOf(n);
          const p = pt(angle, Rr, cx, cy);
          const inner = pt(angle, NUCLEUS_R + 2, cx, cy);
          const Icon = roleIcon(n.r.role || n.r.executor || '');
          const role = drawnTag(n);
          const left = Math.cos((angle * Math.PI) / 180) < 0;
          const isHover = hover === n.r.label;
          // the node IS a tag: a box on the orbit holding the
          // role icon and the role word, anchored outward from the point
          // so the text never sits over the icon — left half the box
          // ends at the point, right half it starts there. On phone the
          // state glyph sits at the head and there is no word at all, so
          // the box is the glyph and the icon. The box's geometry
          // (position, arc, spoke) is instrument units and zooms with the
          // rest; its own size (icon, text, padding) is real pixels
          // converted via `u()`, so the type inside it never does.
          const W = u(tagBoxWidthPx(role, tagFsPx, glyphPx));
          const x0 = left ? p.x - W : p.x;
          const y0 = p.y - u(tagHPx) / 2;
          let ix: number, gx: number = x0 + u(TAG_PAD_PX), tx: number;
          if (isDesktop) {
            ix = x0 + u(TAG_PAD_PX);
            tx = ix + u(TAG_ICON_PX) + u(ICON_TEXT_GAP_PX);
          } else {
            ix = gx + u(GLYPH_PX) + u(GLYPH_GAP_PX);
            tx = ix + u(TAG_ICON_PX) + u(ICON_TEXT_GAP_PX);
          }
          return (
            <g key={n.r.label} style={{ cursor: 'pointer' }}
               onMouseEnter={() => isDesktop && setHover(n.r.label)}
               onMouseLeave={() => isDesktop && setHover(null)}
               onClick={(e) => { if (!isDesktop) e.stopPropagation(); activate(n.r.label); }}>
              {/* the finger's target, phone only: dropping the word took
                  the visible box from ~114px wide to ~28, so the tag on
                  its own is no longer something a thumb can reliably
                  land on. Transparent fill, drawn first so everything
                  else paints over it, and sized from the measured
                  geometry rather than from the 44×44 ideal — at the
                  worst crowding the instrument allows (30 tasks) the
                  nearest neighbours sit 63px apart along a ring and 31px
                  apart between rings, so a target wider or taller than
                  this would start stealing taps from the node next
                  door. */}
              {!isDesktop && (
                <rect x={clampToFrame(x0 + W / 2 - u(TAP_W_PX) / 2, u(TAP_W_PX), cx, Rx)}
                      y={clampToFrame(p.y - u(TAP_H_PX) / 2, u(TAP_H_PX), cy, Ry)}
                      width={u(TAP_W_PX)} height={u(TAP_H_PX)} fill="transparent" />
              )}
              <path d={arcPath(cx, cy, Rr, angle - 16, angle + 16)} fill="none"
                    stroke={n.color} strokeWidth={u(n.state === 'blocked' ? 2 : 1.5)}
                    opacity={n.state === 'failed' ? 0.55 : 1} strokeLinecap="round" />
              <line x1={inner.x} y1={inner.y} x2={p.x} y2={p.y} stroke="var(--line)" strokeWidth={u(0.75)} />
              <rect x={x0} y={y0} width={W} height={u(tagHPx)} rx={u(3)} fill="var(--bg)" stroke={n.color}
                    strokeWidth={u(isHover ? 1.75 : 1.25)} opacity={n.state === 'failed' ? 0.7 : 1} />
              {!isDesktop && (
                <foreignObject x={gx} y={p.y - u(GLYPH_PX) / 2} width={u(GLYPH_PX)} height={u(GLYPH_PX)} style={{ overflow: 'visible' }}>
                  <div style={{ width: '100%', height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                    <StateGlyph state={n.state} />
                  </div>
                </foreignObject>
              )}
              <svg x={ix} y={p.y - u(TAG_ICON_PX) / 2} width={u(TAG_ICON_PX)} height={u(TAG_ICON_PX)} viewBox="0 0 24 24"
                   style={{ color: n.color, overflow: 'visible' }}>
                <Icon size={24} strokeWidth={1.75} />
              </svg>
              {role && (
                <text x={tx} y={p.y + u(tagFsPx) * 0.36} fontSize={u(tagFsPx)} fontFamily="'IBM Plex Mono', ui-monospace, monospace"
                      fill={isHover ? 'var(--fg)' : n.color}>
                  {role}
                </text>
              )}
            </g>
          );
        })}
        {/* the VS Code dock (design §5): one rounded-square node per connected
            folder at the bottom of the dial, past the outermost lane ring, in
            the --ide colour; its open tabs are small satellites on a tight
            circle around it. Drawn after the lanes and independent of them —
            nothing here reads a lane's slot or changes one. */}
        {dock.map((d) => {
          const p = pt(d.angle, DOCK_R, cx, cy);
          const spoke = pt(d.angle, NUCLEUS_R + 2, cx, cy);
          const half = 9;
          const target = isDesktop ? () => bringForward(folderUri(d.scheme, d.folder)) : () => navigate(BOARD);
          return (
            <g key={d.folder} data-dock-node={d.folder}>
              <line x1={spoke.x} y1={spoke.y} x2={p.x} y2={p.y} stroke="var(--line)"
                    strokeWidth={u(0.75)} strokeDasharray={`${u(1.5)} ${u(4)}`} />
              <g style={{ cursor: 'pointer' }}
                 onMouseEnter={() => isDesktop && setDockHover(d.folder)}
                 onMouseLeave={() => isDesktop && setDockHover(null)}
                 onClick={(e) => { e.stopPropagation(); target(); }}>
                <rect x={p.x - half} y={p.y - half} width={2 * half} height={2 * half} rx={u(4)}
                      fill="var(--bg)" stroke="var(--ide)" strokeWidth={u(dockHover === d.folder ? 1.75 : 1.25)} />
                <svg x={p.x - 5.5} y={p.y - 5.5} width={11} height={11} viewBox="0 0 24 24"
                     style={{ color: 'var(--ide)', overflow: 'visible' }}>
                  <Code2 size={24} strokeWidth={1.75} />
                </svg>
              </g>
              {d.satellites.map((sat) => {
                const q = pt(sat.angle, SATELLITE_R, p.x, p.y);
                if (!sat.tab) {
                  const o = pt(sat.angle, SATELLITE_R + 7, p.x, p.y);
                  return (
                    <g key="more" data-satellite-more={sat.more}>
                      <circle cx={q.x} cy={q.y} r={3.2} fill="var(--bg)" stroke="var(--ide)" strokeWidth={u(1)} />
                      <text x={o.x} y={o.y + u(tagFsPx) * 0.36} textAnchor="middle" fontSize={u(tagFsPx)}
                            fontFamily="'IBM Plex Mono', ui-monospace, monospace" fill="var(--ide)">
                        +{sat.more}
                      </text>
                    </g>
                  );
                }
                const tab = sat.tab;
                const st = satelliteState(tab);
                const subs = extras(tab).subagents ?? 0;
                const o = pt(sat.angle, SATELLITE_R + 7, p.x, p.y);
                return (
                  <g key={tab.id} data-satellite={tab.id} data-state={st}
                     opacity={tab.status === 'parked' ? 0.45 : 1} style={{ cursor: 'pointer' }}
                     onMouseEnter={() => isDesktop && setDockHover(d.folder)}
                     onMouseLeave={() => isDesktop && setDockHover(null)}
                     onClick={(e) => {
                       e.stopPropagation();
                       if (isDesktop) bringForward(tabUri(d.scheme, tab.id)); else navigate(BOARD);
                     }}>
                    <title>{tabLine(tab, updatedAt.get(tab.id))}</title>
                    {st === 'waiting' && (
                      <>
                        <circle cx={q.x} cy={q.y} r={5.2} fill="none" stroke="var(--accent)" strokeWidth={u(1.5)} />
                        <path d={`M ${q.x} ${q.y - 2.4} L ${q.x + 2.2} ${q.y + 1.8} L ${q.x - 2.2} ${q.y + 1.8} Z`} fill="var(--accent)" />
                      </>
                    )}
                    {st !== 'waiting' && (
                      <circle cx={q.x} cy={q.y} r={3.4} fill={st === 'busy' ? 'var(--ide)' : 'var(--bg)'}
                              stroke="var(--ide)" strokeWidth={u(1.25)} />
                    )}
                    {subs > 0 && (
                      <text x={o.x} y={o.y + u(tagFsPx) * 0.36} textAnchor="middle" fontSize={u(tagFsPx)}
                            fontFamily="'IBM Plex Mono', ui-monospace, monospace" fill="var(--fg-muted)">
                        {subs}
                      </text>
                    )}
                  </g>
                );
              })}
            </g>
          );
        })}
      </svg>
      {/* the nucleus face: the one continuous motion (its blink) */}
      {(() => {
        const c = toPx({ x: cx, y: cy });
        return (
          <div className="pointer-events-none absolute flex items-center justify-center"
               style={{ left: c.x - 40, top: c.y - 20, width: 80, height: 40 }}>
            <NucleusFace activity={activity === 'muted' ? 'listening' : activity}
                         px={Math.max(12, Math.round(NUCLEUS_R * 0.62 * px))} />
          </div>
        );
      })()}
      {/* the card: one per live node, collapsed to title + state by
          default, growing in place to the full read on hover/click of
          either the card or the node itself. Anchor (side/edge/top) is
          fixed — decided once from geometry alone in `cards` above, never
          from hover, and never flips to the node's opposite hemisphere —
          so it never moves for its own expand/collapse: only width/height
          animate, capped at whatever room that one side actually has
          (`expandedW`). (A reactive/flipping anchor was tried and broken
          two different ways: flipping it out from under a stationary
          cursor stranded the pointer outside the new box, firing
          mouseleave, collapsing it back under the cursor, firing
          mouseenter again — an infinite open/close flicker; and even
          decided up front, a flip can swing a card across the nucleus for
          a node that's only modestly off-centre.) Expanding a neighbour
          never moves another card — it only overlays (z-index) while
          it's open. Clickable at both sizes; opens the same task popup
          the node itself does. */}
      {cards.map((c) => {
        const { n } = c;
        const expanded = hover === n.r.label;
        const r = n.r;
        const question = n.state === 'blocked' && r.question;
        const action = n.state === 'blocked' ? 'click to answer ›'
          : n.state === 'running' ? 'click to open ›' : 'click to see the log ›';
        const width = expanded ? c.expandedW : CARD_W;
        // mobile's growth axis is vertical, so unlike expandedW (capped
        // against horizontal room up front, in `cards`) the expanded
        // height has to be capped here against whatever room is actually
        // left between the card's fixed near edge and the container's
        // top/bottom — it depends on the record (task/question/dirty
        // rows), which isn't known until this map runs
        const height = !expanded ? CARD_H
          : c.mode === 'desktop' ? expandedHeight(n)
          : Math.min(expandedHeight(n), c.hemi === 'bottom' ? dims.h - PHONE_PAD - c.nearY : c.nearY - PHONE_PAD);
        // the notch sits on the card's edge nearest the node — the edge
        // opposite the direction the card grows away in — same shape as
        // the tooltip's Arrow, drawn by hand since this surface isn't
        // Radix-positioned (see RaisedSurface.tsx). It targets the node's
        // own position, which is also the collapsed card's centre on the
        // perpendicular axis — so collapsed it reads as a speech-bubble
        // tail. The card only grows away from that fixed near edge,
        // though, so past the collapsed size the target ends up off the
        // growing edge, reading as a stray mark rather than a pointer.
        // Shown collapsed only.
        let anchorStyle: { left?: number; right?: number; top?: number; bottom?: number };
        let notchSide: 'left' | 'right' | 'top' | 'bottom';
        let notchOffset: number;
        if (c.mode === 'desktop') {
          anchorStyle = { ...(c.side === 'right' ? { left: c.edge } : { right: dims.w - c.edge }), top: c.top };
          notchSide = c.side === 'right' ? 'left' : 'right';
          notchOffset = Math.min(Math.max(c.anchorY - c.top, 8), height - 8);
        } else {
          anchorStyle = {
            ...(c.hSide === 'right' ? { left: c.edgeX } : { right: dims.w - c.edgeX }),
            ...(c.hemi === 'bottom' ? { top: c.nearY } : { bottom: dims.h - c.nearY }),
          };
          notchSide = c.hemi === 'bottom' ? 'top' : 'bottom';
          const boxLeft = c.hSide === 'right' ? c.edgeX : c.edgeX - CARD_W;
          notchOffset = Math.min(Math.max(c.anchorX - boxLeft, 8), CARD_W - 8);
        }
        return (
          <div key={n.r.label}
               className={`absolute cursor-pointer ${RAISED_SURFACE}`}
               style={{
                 ...anchorStyle, width, height,
                 zIndex: expanded ? 10 : 1,
                 // growing (enter) is the slower, revealing motion; collapsing
                 // (exit) is faster — the file's own asymmetry, applied to a
                 // resize instead of an opacity/position change
                 transition: expanded
                   ? 'width var(--dur-enter) var(--ease-enter), height var(--dur-enter) var(--ease-enter)'
                   : 'width var(--dur-exit) var(--ease-move), height var(--dur-exit) var(--ease-move)',
               }}
               onMouseEnter={() => isDesktop && setHover(n.r.label)}
               onMouseLeave={() => isDesktop && setHover(null)}
               onClick={(e) => { if (!isDesktop) e.stopPropagation(); activate(n.r.label); }}>
            <div className="h-full w-full overflow-hidden px-sm py-sm">
              {expanded ? (
                <>
                  <div className="flex items-center gap-sm">
                    <span className="rounded-sm border px-xs py-3xs font-mono text-label" style={{ color: n.color, borderColor: n.color }}>
                      {n.tag}
                    </span>
                    <span className="flex items-center gap-2xs font-mono text-label text-fg-faint">
                      <StateGlyph state={n.state} />
                      {stateWord(n)}
                    </span>
                  </div>
                  <div className="mt-xs flex items-center gap-xs truncate">
                    <span className="truncate text-body text-fg">{r.title || r.label}</span>
                  </div>
                  {r.task && <div className="mt-2xs line-clamp-2 text-body text-fg-muted">{r.task}</div>}
                  {question && (
                    <div className="mt-xs rounded-sm border-l-2 pl-sm text-body text-fg" style={{ borderColor: 'var(--accent)' }}>“{r.question}”</div>
                  )}
                  {(r.dirty_files ?? 0) > 0 && (
                    <div className="mt-2xs font-mono text-label" style={{ color: 'var(--speaking)' }}>{r.dirty_files} dirty</div>
                  )}
                  <div className="mt-sm font-mono text-label" style={{ color: 'var(--listening)' }}>{action}</div>
                </>
              ) : (
                <>
                  <div className="truncate text-label text-fg">{r.title || r.label}</div>
                  <div className="flex items-center gap-2xs truncate font-mono text-label" style={{ color: n.color }}>
                    <StateGlyph state={n.state} />
                    {stateWord(n)}
                  </div>
                </>
              )}
            </div>
            <RaisedNotch side={notchSide} offset={notchOffset} hidden={expanded} />
          </div>
        );
      })}
      {/* the dock's card: the folder, then one line per tab. Anchored by its
          bottom edge beside the node, so growing to the full read grows up
          and away from the frame's floor. Desktop only — a phone's tap goes
          to the board, and the editor action is not offered there. */}
      {isDesktop && (() => {
        const items = dock.map((d) => {
          const a = toPx(pt(d.angle, DOCK_R, cx, cy));
          const side: 'left' | 'right' = Math.cos((d.angle * Math.PI) / 180) < -0.01 ? 'left' : 'right';
          return { d, side, edge: side === 'right' ? a.x + 22 : a.x - 22, bottom: dims.h - (a.y + CARD_H / 2) };
        });
        (['left', 'right'] as const).forEach((side) => {
          let cursor = 4;
          for (const it of items.filter((x) => x.side === side).sort((x, y) => x.bottom - y.bottom || x.d.folder.localeCompare(y.d.folder))) {
            it.bottom = Math.max(it.bottom, cursor);
            cursor = it.bottom + CARD_H + STACK_GAP;
          }
        });
        return items.map(({ d, side, edge, bottom }) => (
          <DockCard key={d.folder} d={d} side={side} edge={edge} bottom={bottom}
                    expanded={dockHover === d.folder} width={dockHover === d.folder ? EXPANDED_W : CARD_W}
                    updatedAt={updatedAt} dimsW={dims.w}
                    onEnter={() => setDockHover(d.folder)} onLeave={() => setDockHover(null)}
                    onForward={() => bringForward(folderUri(d.scheme, d.folder))}
                    onTabForward={(id) => bringForward(tabUri(d.scheme, id))}
                    onStream={(label) => connection?.act('show_agent', { label })}
                    onBoard={() => navigate(BOARD)} />
        ));
      })()}
      {/* zoom is a fact of the layout, not a control */}
      <span className="sr-only">{`zoom ${zoom.toFixed(2)}`}</span>
    </div>
  );
}

/** One folder's card on the dock: collapsed it is the name and the tab count;
 *  on hover it lists every tab with **Show stream**, and **Open on board**. */
function DockCard({ d, side, edge, bottom, expanded, width, updatedAt, dimsW, onEnter, onLeave, onForward, onTabForward, onStream, onBoard }: {
  d: DockNode; side: 'left' | 'right'; edge: number; bottom: number; expanded: boolean; width: number;
  updatedAt: Map<string, number>; dimsW: number;
  onEnter: () => void; onLeave: () => void; onForward: () => void;
  onTabForward: (id: string) => void; onStream: (label: string) => void; onBoard: () => void;
}) {
  const room = side === 'right' ? dimsW - edge : edge;
  const w = Math.max(132, Math.min(width, room));
  return (
    <div data-dock-card={d.folder}
         className={`absolute ${RAISED_SURFACE}`}
         style={{
           ...(side === 'right' ? { left: edge } : { right: dimsW - edge }), bottom, width: w,
           zIndex: expanded ? 10 : 1,
           transition: expanded
             ? 'width var(--dur-enter) var(--ease-enter)'
             : 'width var(--dur-exit) var(--ease-move)',
         }}
         onMouseEnter={onEnter} onMouseLeave={onLeave}>
      <div className="max-h-64 overflow-y-auto px-sm py-sm">
        <button type="button" onClick={onForward} className="block w-full truncate text-left text-label text-fg">
          {d.name}
        </button>
        <div className="truncate font-mono text-label" style={{ color: 'var(--ide)' }}>
          {d.tabs.length === 1 ? '1 chat' : `${d.tabs.length} chats`} · VS Code
        </div>
        {expanded && (
          <>
            <ul className="mt-xs flex flex-col gap-2xs">
              {d.tabs.map((t) => (
                <li key={t.id} className="flex items-center gap-sm">
                  <button type="button" onClick={() => onTabForward(t.id)}
                          className="min-w-0 flex-1 truncate text-left text-body text-fg-muted">
                    {tabLine(t, updatedAt.get(t.id))}
                  </button>
                  <button type="button" onClick={() => onStream(t.id)}
                          className="shrink-0 font-mono text-label" style={{ color: 'var(--listening)' }}>
                    Show stream
                  </button>
                </li>
              ))}
            </ul>
            <button type="button" onClick={onBoard} className="mt-sm font-mono text-label" style={{ color: 'var(--listening)' }}>
              Open on board ›
            </button>
          </>
        )}
      </div>
    </div>
  );
}

/** ALT B — the rack: channel strips, needs-you racked to the top, an
 *  8-segment activity meter per agent fed by real tool-call counts.
 *  Behind a flag; the same slice and click-to-open as ALT A. */
export function Rack({ records, onOpen, ide = NO_TABS }: {
  records: AgentRecord[]; onOpen?: (label: string) => void;
  /** the `ide` slice's tabs: each connected folder is the first row */
  ide?: Record<string, IdeTab>;
}) {
  const navigate = useNavigate();
  const isDesktop = useIsDesktop();
  const dock = useMemo(() => dockLayout(ide), [ide]);
  const open = (label: string) => onOpen ? onOpen(label) : navigate(`/tasks?task=${encodeURIComponent(label)}`);
  const nodes = layout(records);
  const order: Record<Node['state'], number> = { blocked: 0, running: 1, unseen: 2, failed: 3 };
  const rows = [...nodes].sort((a, b) => order[a.state] - order[b.state]);
  if (rows.length === 0 && dock.length === 0) {
    return <EmptyLine>Nothing running</EmptyLine>;
  }
  const updatedAt = new Map(records.filter((r) => r.kind === 'ide' && r.updated_at).map((r) => [r.label, r.updated_at as number]));
  const forward = (uri: string) => { void openEditor(uri).catch(() => { /* the OS declined */ }); };
  return (
    <div className="flex w-full max-w-md flex-col gap-xs">
      <div className="font-mono text-body text-fg-faint">the team · needs-you racked to the top</div>
      {dock.map((d) => (
        <div key={d.folder} data-rack-folder={d.folder}
             className="flex flex-col gap-2xs rounded-sm border border-line bg-raised px-sm py-xs"
             style={{ borderLeft: '2px solid var(--ide)' }}>
          <button type="button" className="flex items-center gap-md text-left"
                  onClick={() => (isDesktop ? forward(folderUri(d.scheme, d.folder)) : navigate(BOARD))}>
            <Code2 size={ICON.inline} strokeWidth={1.5} style={{ color: 'var(--ide)' }} />
            <span className="min-w-0 flex-1 truncate text-body text-fg">{d.name}</span>
            <span className="font-mono text-label text-fg-faint">VS Code · {d.tabs.length === 1 ? '1 chat' : `${d.tabs.length} chats`}</span>
          </button>
          {d.tabs.map((t) => (
            <div key={t.id} className="flex items-center gap-sm pl-2xl">
              <span className="min-w-0 flex-1 truncate font-mono text-label text-fg-faint">{tabLine(t, updatedAt.get(t.id))}</span>
              <button type="button" className="shrink-0 font-mono text-label" style={{ color: 'var(--listening)' }}
                      onClick={() => connection?.act('show_agent', { label: t.id })}>
                Show stream
              </button>
            </div>
          ))}
        </div>
      ))}
      {rows.map((n) => {
        const Icon = roleIcon(n.r.role || n.r.executor || '');
        const lit = Math.min(8, Math.round(((n.r.tool_uses ?? 0) % 40) / 5));
        return (
          <button key={n.r.label} onClick={() => open(n.r.label)}
                  className="flex items-center gap-md rounded-sm border border-line bg-raised px-sm py-xs text-left"
                  style={{ borderLeft: `2px solid ${n.color}` }}>
            <Icon size={ICON.inline} strokeWidth={1.5} style={{ color: n.color }} />
            <span className="flex min-w-0 flex-1 flex-col">
              <span className="truncate text-body text-fg">{n.r.title || n.r.label}</span>
              <span className="truncate font-mono text-label text-fg-faint">
                {n.tag} · {n.state}{n.state === 'blocked' && n.r.question ? ` · “${n.r.question}”` : ''}
              </span>
            </span>
            <span className="flex gap-3xs" aria-label={`${n.r.tool_uses ?? 0} tool calls`}>
              {Array.from({ length: 8 }, (_, i) => (
                <span key={i} className="inline-block h-2.5 w-1 rounded-[1px]"
                      style={{ background: i < lit ? n.color : 'var(--line)' }} />
              ))}
            </span>
            <span className="font-mono text-body text-fg-faint">{ago(n.r.spawned_at)}</span>
          </button>
        );
      })}
    </div>
  );
}
