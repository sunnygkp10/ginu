/**
 * The machine channel's own feed: the ops
 * log that sits below the orbital instrument, apart from the conversation
 * so a work burst never buries the exchange (A3). A plain `font-mono
 * text-body` list, newest at the bottom — rows carry the glyph they
 * already carry on the wire (baked into `text` at the Python emission
 * site, e.g. `✔ [label] finished`, `⟩ Read · path`), so this never
 * invents a second glyph vocabulary. No grouping, no expander at desktop
 * width, no severity colouring beyond `error` (and `diff.remove`, which
 * the backend already colours as the same severity — `ui.py` PALETTE)
 * keeping `--error` — this is a log, and its virtue is that it does not
 * compete with anything.
 *
 * Two structural rows, neither carried on the wire, both positioned by
 * watching props change rather than by a per-line timestamp — the
 * slice's `lines` are bare `{kind, text}` (`MachineChannelSlice`,
 * `schema.py`), the same shape `ConversationSlice.lines` has always been.
 * `Conversation.tsx`'s `mark` row already solves "the wire carries no
 * per-line time" the same way: stamp on first sight, client side. Here
 * that means remembering, the instant a boundary crosses, how many rows
 * had already been seen — `pause_at` flipping 0 → non-zero for the
 * since-pause divider, `turnCount` (the conversation's `turn_count`)
 * advancing for a turn-tick hairline — rather than trying to recover
 * history the wire never sent. A component that mounts mid-pause has the
 * same blind spot `MarkRow` has on a fresh mount: it can only place a
 * boundary it was there to see.
 *
 * Only this component's own props drive it (no store reads) — wiring it
 * into Home's live state is D3's job, not this one's.
 */

import { useRef, useState } from 'react';
import type { LineKind } from 'vori-types';
import { Divider } from '../../components/Divider';

export interface MachineLine {
  kind: LineKind;
  text: string;
}

export interface MachineFeedData {
  lines: MachineLine[];
  /** wall time of the open pause marker, or 0 when not paused (A4) */
  pause_at: number;
}

/** Kinds whose backend colour is the same severity red as `error`
 *  (`ui.py` PALETTE: `diff.remove` is deliberately `error` again) — the
 *  one exception §5 allows to "no severity colouring beyond error". */
const ERROR_LIKE = new Set<string>(['error', 'diff.remove']);

function clockTime(ms: number): string {
  return new Date(ms).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}

/** The since-pause divider (§5, §6.5): centred and faint, same language
 *  `Conversation.tsx`'s `MarkRow` uses for the pause/resume marks it sits
 *  next to, one pane over. `at` is a real wall-clock second count off the
 *  backend (`pause_at`), unlike a mark's client-stamped time. */
function SincePauseDivider({ at }: { at: number }) {
  return (
    <div className="my-2xs flex items-center gap-sm text-body text-fg-faint" role="separator">
      <Divider placement="row" className="flex-1 !mx-0" />
      <span className="text-label">since pause · {clockTime(at * 1000)}</span>
      <Divider placement="row" className="flex-1 !mx-0" />
    </div>
  );
}

/** A turn-tick hairline (§5): so a burst of tool rows can be read against
 *  "which reply was this" without a timestamp on every row. */
function TurnTick({ turn }: { turn: number }) {
  return (
    <div className="my-2xs flex items-center gap-sm text-fg-faint" role="separator">
      <Divider placement="row" className="flex-1 !mx-0" />
      <span className="text-label">turn {turn}</span>
      <Divider placement="row" className="flex-1 !mx-0" />
    </div>
  );
}

/** One row of the log. Collapsed (mobile-first CSS — the only state that
 *  ever applies below `md`) truncates to one line with an ellipsis; a
 *  multi-line entry's embedded `\n`s collapse under `whitespace-nowrap`
 *  exactly like any other whitespace, so a tool row never wraps into
 *  three lines by default without any special-casing here. Tapping it
 *  expands to the full text — `whitespace-pre` only when the text
 *  actually has embedded newlines (a Bash command), plain wrap otherwise.
 *  `md:` overrides always show the full text regardless of `expanded` —
 *  there is no expander at desktop width (§5); the tap handler is simply
 *  inert there rather than needing its own desktop/phone branch. */
function MachineRow({ line }: { line: MachineLine }) {
  const [expanded, setExpanded] = useState(false);
  const text = line.text.replace(/^\s+/, '');
  const multiline = text.includes('\n');
  const severity = ERROR_LIKE.has(line.kind) ? 'text-error' : 'text-fg-faint';

  const collapsedCls = 'overflow-hidden text-ellipsis whitespace-nowrap';
  const expandedCls = multiline ? 'whitespace-pre' : 'whitespace-normal break-words';
  const desktopCls = 'md:overflow-visible md:text-clip md:whitespace-pre-wrap md:break-words';

  return (
    <button
      type="button"
      aria-expanded={expanded}
      onClick={() => setExpanded((e) => !e)}
      className={`block w-full min-w-0 text-left font-mono text-body ${severity} ${desktopCls} ${expanded ? expandedCls : collapsedCls}`}
    >
      {text}
    </button>
  );
}

type FeedItem =
  | { type: 'row'; key: string; line: MachineLine }
  | { type: 'divider'; key: string; at: number }
  | { type: 'tick'; key: string; turn: number };

/** The impure half: remembers, in refs, the row-count boundary at the
 *  instant `pauseAt` flips 0 → non-zero (the since-pause divider) and at
 *  every increment of `turnCount` (a turn-tick hairline per advance, not
 *  just the latest — a session may render several turns' worth of rows
 *  while mounted). Mutating a ref mid-render and reading it back in the
 *  same pass — rather than `useEffect` + a second render — is what keeps
 *  the boundary visible on the very render that crossed it; React's
 *  StrictMode double-invoke is safe here because the "already seen this
 *  value" guard is updated before the mutation, so the second pass is a
 *  no-op, not a double-append. */
function useFeedBoundaries(lines: MachineLine[], pauseAt: number, turnCount: number) {
  const prevPauseAt = useRef(pauseAt);
  const pauseBoundary = useRef<number | null>(null);
  if (prevPauseAt.current !== pauseAt) {
    if (pauseAt !== 0 && prevPauseAt.current === 0) {
      pauseBoundary.current = lines.length;
    } else if (pauseAt === 0) {
      pauseBoundary.current = null;
    }
    prevPauseAt.current = pauseAt;
  }

  const prevTurnCount = useRef(turnCount);
  const turnTicks = useRef<Array<{ turn: number; index: number }>>([]);
  if (prevTurnCount.current !== turnCount) {
    if (turnCount > prevTurnCount.current) {
      turnTicks.current = [...turnTicks.current, { turn: turnCount, index: lines.length }];
    }
    prevTurnCount.current = turnCount;
  }

  return { pauseBoundary: pauseAt !== 0 ? pauseBoundary.current : null, turnTicks: turnTicks.current };
}

function buildFeedItems(
  lines: MachineLine[],
  pauseAt: number,
  pauseBoundary: number | null,
  turnTicks: Array<{ turn: number; index: number }>,
): FeedItem[] {
  const items: FeedItem[] = [];
  const keyCounts = new Map<string, number>();
  // The counter must key off exactly what the key is BUILT from, not off
  // the full text: two lines that first differ past character 80 got
  // separate counts (n=0 each) and then collapsed to the same truncated
  // key, which React reports as duplicate children and answers by
  // duplicating or omitting rows. Long tool paths do this routinely —
  // seen live on 5173 with `└─ ◈ /private/tmp/claude-501/…`, where the
  // session id sits past the cut.
  const keyFor = (kind: string, text: string) => {
    const sig = `${kind}|${text.slice(0, 80)}`;
    const n = keyCounts.get(sig) ?? 0;
    keyCounts.set(sig, n + 1);
    return `${sig}|${n}`;
  };

  const ticksAt = (index: number) => turnTicks.filter((t) => t.index === index);

  for (let i = 0; i <= lines.length; i++) {
    if (pauseBoundary === i) items.push({ type: 'divider', key: 'since-pause', at: pauseAt });
    for (const t of ticksAt(i)) items.push({ type: 'tick', key: `turn-${t.turn}`, turn: t.turn });
    if (i < lines.length) {
      const line = lines[i];
      items.push({ type: 'row', key: keyFor(line.kind, line.text), line });
    }
  }
  return items;
}

export function MachineFeed({ machine, turnCount }: { machine: MachineFeedData; turnCount: number }) {
  const { lines, pause_at: pauseAt } = machine;
  const { pauseBoundary, turnTicks } = useFeedBoundaries(lines, pauseAt, turnCount);
  const items = buildFeedItems(lines, pauseAt, pauseBoundary, turnTicks);

  return (
    <div className="flex flex-col gap-3xs px-lg py-sm font-mono text-body">
      {items.map((item) => {
        if (item.type === 'divider') return <SincePauseDivider key={item.key} at={item.at} />;
        if (item.type === 'tick') return <TurnTick key={item.key} turn={item.turn} />;
        return <MachineRow key={item.key} line={item.line} />;
      })}
    </div>
  );
}
