/**
 * The conversation, in the terminal's own grammar (vori/ui.py §13): every
 * line is inline and compact, mono at UI size. A `you` turn is one line —
 * `▌ robin  text` — gutter bar + bold lowercase name in the warm hue, text
 * flowing on the same line with a hanging wrap. Ginu's turn is a `▌ … Ginu`
 * header printed once, then indented sentences; tool branches (`├─`/`└─`)
 * and events stay faint. The live server sends the terminal's printed form
 * verbatim, so the parser reads the prefix out of the text rather than
 * adding a second label on top of it; bare fixture lines fall back to a
 * synthesised prefix. The speaking line is the same shape with the
 * not-yet-heard remainder in fg-faint (karaoke off `speaking.cues` + the
 * level feed); an interruption puts a teal ✂ at the cut point. The forecast
 * queue (`pending`) folds into that same paragraph, in the identical faint
 * style as the unspoken tail, so the whole thing reads as one paragraph
 * being lit as it's said rather than a line with a counter beneath it —
 * and because it's rendered straight off the store on every pass, a barge
 * that empties the queue makes the queued text vanish for free. The live
 * partial is not part of this block — it renders in the draft, the last item (Draft).
 * A `claude` line stamped `markdown` (textrender) was written
 * while the turn was being READ, not heard — text mode, or the dead-speaker
 * fallback — and skips all of the above: no karaoke, no forecast, no
 * sentence-joined paragraph. It renders through the scratchpad's one prose
 * renderer instead (`VoriMarkdownParagraph`), because a typed reply keeps
 * its headings, lists and blank lines, and joining it into spoken prose is
 * exactly the bug this fixes. A spoken turn (no flag) is completely
 * unaffected — the two paths never touch the same line.
 */

import { ArrowDown, History, Plus } from 'lucide-react';
import { Skeleton } from '../../components/SurfaceSkeleton';
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import type { Component, ConversationLine, LineKind } from 'vori-types';
import { Button } from '../../components/Button';
import { FindBar, FindButton } from '../../find/FindBar';
import { useFindPanel, type FindPanel } from '../../find/useFindPanel';
import { useSearchUi } from '../../search/searchUi';
import { connection } from '../../connection/connection';
import { useGlobalScratchpad } from '../../scratchpad/occupant';
import { rawSource, RenderSkeleton } from '../../scratchpad/renderers';
import { SystemLine } from './SystemLine';
import { useConversation, useReceived } from '../../store/slices';
import { useKaraokeChars } from './useKaraokeChars';
import { PaneHeader } from '../../components/Header';
import { Divider } from '../../components/Divider';
import { useConversationScroll } from './conversationScroll';
import { useLive } from '../../store/live';
import { usePendingSay } from '../../store/pendingSay';
import { firstNewLine, type ConvoLine } from '../../store/convoLines';
import { useWiredStore } from '../../store/wired';
import { BRAND } from '../../brand';
import { ICON } from '../../components/icons'

// The scratchpad's one prose renderer, reused rather than forked — imported
// directly (not through renderers.tsx's `Markdown`) so a text-mode turn is
// NOT wrapped in `.doc-prose`: that class is the long-form reading register
// (About pages, the scratchpad's own markdown pane), a deliberately bigger
// scale than the rest of the app. The transcript sits beside `you`/`vori`
// lines at the app's ordinary text-body scale, so a text-mode reply's
// headings and lists resolve against the same six roles everything else in
// it does, not a second size introduced just for this one block.
const MarkdownView = lazy(() => import('../../scratchpad/MarkdownView'));

/** A spoken turn is plain text, not markdown (see the module doc) — no
 *  parser runs over it — so a URL a person or Ginu actually said needs its
 *  own detection here rather than inheriting MarkdownView's autolinking.
 *  Stops at whitespace and the trailing punctuation prose tends to wrap a
 *  URL in ('.', ',', ')', etc — so "see ginu.ai." doesn't pull the period
 *  into the link. */
const URL_RE = /https?:\/\/[^\s<>"')\]]*[^\s<>"')\].,;:!?]/g;

/** Splits `text` into an ordered run of plain segments and bare URLs. */
function splitLinks(text: string): Array<{ url: string } | { text: string }> {
  const parts: Array<{ url: string } | { text: string }> = [];
  let last = 0;
  for (const m of text.matchAll(URL_RE)) {
    const start = m.index;
    if (start > last) parts.push({ text: text.slice(last, start) });
    parts.push({ url: m[0] });
    last = start + m[0].length;
  }
  if (last < text.length) parts.push({ text: text.slice(last) });
  return parts;
}

/** A bare URL, opened externally. The desktop shell (WRY) already routes an
 *  off-origin `target="_blank"` click to the OS browser instead of a second
 *  in-app window — the same pattern MarkdownView's `a` renderer and
 *  ArtifactGroups' link button already rely on, so this needs no Tauri API
 *  call of its own. */
function AutoLink({ href }: { href: string }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className="underline decoration-line underline-offset-2 hover:decoration-fg"
      style={{ color: 'var(--listening)' }}
    >
      {href}
    </a>
  );
}

/** `body`, auto-linked, with the karaoke split applied only to the plain
 *  runs around a link — a URL keeps one colour and one identity throughout
 *  rather than fracturing into a spoken half and an unspoken half, which
 *  would leave two separate anchors for what is one address. */
function renderLinkedKaraoke(body: string, cut: number, keyPrefix: string): ReactNode {
  let offset = 0;
  return splitLinks(body).map((part, i) => {
    if ('url' in part) {
      offset += part.url.length;
      return <AutoLink key={`${keyPrefix}-${i}`} href={part.url} />;
    }
    const start = offset;
    offset += part.text.length;
    const localCut = Math.min(Math.max(cut - start, 0), part.text.length);
    return (
      <span key={`${keyPrefix}-${i}`}>
        <span className="text-fg">{part.text.slice(0, localCut)}</span>
        <span className="text-fg-faint">{part.text.slice(localCut)}</span>
      </span>
    );
  });
}

/** One component's history in the transcript:
 *  collapsed, a single line — type and title. Expanded, the RAW source —
 *  verbatim, monospace, selectable — never a rendered copy. Expanding
 *  also re-pushes the payload to the scratchpad (client-side; the stub
 *  holds its own object, no server round trip), so one gesture gives
 *  both the source and the render. Collapsing takes the local render
 *  back down. A stub only ever lives in the Home transcript, so it only
 *  ever targets Home's global pad, never Work's local one. */
function ComponentStub({ obj }: { obj: Component }) {
  const [open, setOpen] = useState(false);
  const push = useGlobalScratchpad((s) => s.push);
  const clear = useGlobalScratchpad((s) => s.clear);
  const held = useGlobalScratchpad((s) => s.obj);
  const raw = rawSource(obj);
  return (
    <div className={BLOCK} style={HANG}>
      <button
        onClick={() => {
          const next = !open;
          setOpen(next);
          if (next) push(obj);
          else if (held && rawSource(held) === raw) clear();
        }}
        className={`block w-full text-left font-mono text-body text-fg-faint transition hover:text-fg-muted ${BLOCK}`}
      >
        {open ? '▾' : '▸'} {String(obj.type)}
        {obj.title ? ` · ${String(obj.title)}` : ''}
      </button>
      {open && (
        <pre className={`mt-2xs select-text rounded-sm bg-sunken p-md font-mono text-body text-fg-muted ${PRE_BLOCK}`}>
          {raw}
        </pre>
      )}
    </div>
  );
}

/** `▌ label  rest` → {label, body}; null for anything else. */
function splitPrefix(text: string): { label: string; body: string } | null {
  const m = /^▌\s+(\S+)\s+([\s\S]*)$/.exec(text);
  return m ? { label: m[1], body: m[2] } : null;
}

/** Hanging wrap: continuation rows indent under the text, like the terminal. */
const HANG = { paddingLeft: '1.4rem', textIndent: '-1.4rem' } as const;

/** Every transcript block's one width knob (decision : fill the
 *  panel's breadth on an ultrawide instead of capping at 46rem). `min-w-0`
 *  lets a block actually shrink below its content's intrinsic width inside
 *  the flex column — without it a long unbroken token (a tool name, a URL)
 *  grows the column instead of wrapping, which is what put a horizontal
 *  scrollbar on the phone pane and stole the swipe gesture between the
 *  conversation and the scratchpad (task 12, PaneSwipe). `break-words`
 *  wraps that token at the panel edge instead. */
const BLOCK = 'min-w-0 break-words';

/** The `<pre>` blocks (a raw component source, a shell command echo): below
 *  md there is no room for a second, nested horizontal scroller — it would
 *  just relocate the swipe-stealing overflow one level down — so lines wrap
 *  in place. At md and up the panel is wide enough that a real scroller
 *  reads better than a wall of wrapped code, so it reverts to the original
 *  horizontal scroll. */
const PRE_BLOCK = 'whitespace-pre-wrap break-words md:whitespace-pre md:overflow-x-auto';

/** A RUN of consecutive `you`/`barge` lines is one turn that the turn-
 *  detector happened to cut into several wire frames — `robin  foo` /
 *  `robin  bar` stacked is an artifact of when the user paused, not three things
 *  they said. Each line still carries its own `▌ label  ` prefix (the label
 *  is only ever the same person twice in a row, but the prefix belongs to
 *  the LINE, not the run), so every one gets stripped before the bodies
 *  join into one hanging-wrapped paragraph under a single gutter bar. */
function YouGroup({ lines }: { lines: ConversationLine[] }) {
  const first = splitPrefix(lines[0].text);
  const label = first?.label ?? 'you';
  // A typed or pasted turn is stamped `markdown` by the backend (`speaker`'s
  // `typed`): it renders through the same renderer as Ginu's text-mode
  // replies. A spoken turn never carries it and stays the plain run below.
  if (lines.some((l) => l.markdown)) {
    const text = lines.map((l) => splitPrefix(l.text)?.body ?? l.text).join('\n\n');
    return <YouMarkdown label={label} text={text} />;
  }
  const body = lines.map((l) => splitPrefix(l.text)?.body ?? l.text).join(' ');
  return (
    <div className={`${BLOCK} pt-xs`} style={HANG}>
      <span className="font-semibold" style={{ color: 'var(--you)' }}>▌ {label}  </span>
      {/* The user's words carry their own hue too, not just their name: with both
          turns in --fg the transcript read as one continuous voice and you
          had to find the gutter bar to tell who was speaking. Tinting the USER's
          side rather than muting Ginu's keeps the prose you actually read
          at full strength. --you is per palette (themes/*.css), a soft
          tint of the theme's own hue; palettes.test.ts holds it to AA on
          every surface and keeps it apart from --fg, the accent and the
          error/ok text. It used to be --listening, a voice-state colour
          every palette sets to the same mint, so the user's lines never moved
          with the theme. */}
      <span style={{ color: 'var(--you)' }}>
        {splitLinks(body).map((part, i) =>
          'url' in part ? <AutoLink key={i} href={part.url} /> : <span key={i}>{part.text}</span>,
        )}
      </span>
    </div>
  );
}

/** The user's typed or pasted turn, rendered as markdown by the scratchpad's one
 *  prose renderer (raw HTML is never parsed; links open in a new tab). The
 *  bubble keeps its own look: the gutter label and the user's --you hue, which
 *  `inherit` hands down so nothing inside re-tints to Ginu's grey. */
function YouMarkdown({ label, text }: { label: string; text: string }) {
  return (
    <div className={`${BLOCK} flex items-start gap-0 pt-xs`}>
      <span className="shrink-0 whitespace-pre font-semibold" style={{ color: 'var(--you)' }}>▌ {label}  </span>
      <div className="min-w-0 flex-1" style={{ color: 'var(--you)' }}>
        <Suspense fallback={<RenderSkeleton kind="markdown" />}>
          <MarkdownView text={text} narrow inherit />
        </Suspense>
      </div>
    </div>
  );
}

/** Splits the raw forecast queue into paragraph-worthy runs the same way a
 *  blank committed sentence ends a run in `buildBlocks`: a blank entry closes
 *  the group it's in rather than rendering as a lit gap, and an all-blank or
 *  trailing blank produces no group at all. */
function groupPending(pending: string[]): string[][] {
  const groups: string[][] = [[]];
  for (const raw of pending) {
    const body = raw.replace(/^ {2}/, '');
    if (body.trim() === '') {
      if (groups[groups.length - 1].length) groups.push([]);
      continue;
    }
    groups[groups.length - 1].push(body);
  }
  return groups.filter((g) => g.length > 0);
}

/** The forecast, appended after the speaking line in the identical
 *  fg-faint the karaoke split already gives its unspoken tail — so there is
 *  no seam between what's spoken, what's being spoken, and what's queued.
 *  A blank entry breaks the run into a fresh faint paragraph below, same as
 *  a blank committed sentence does. Reads straight off `convo.pending` on
 *  every render, so a barge that clears the queue drops this to nothing on
 *  its own — no local state to reset. */
function PendingTail({ pending }: { pending?: string[] }) {
  const groups = pending?.length ? groupPending(pending) : [];
  if (!groups.length) return null;
  const [first, ...rest] = groups;
  return (
    <>
      <span className="text-fg-faint">{' '}{first.join(' ')}</span>
      {rest.map((g, i) => (
        <div key={i} className={`${BLOCK} text-fg-faint`} style={{ paddingLeft: '1.4rem' }}>
          {g.join(' ')}
        </div>
      ))}
    </>
  );
}

function VoriLine({ text, interrupted, faintFrom, pending }: {
  text: string;
  interrupted?: boolean;
  /** karaoke: characters from here on have not been spoken yet */
  faintFrom?: number;
  /** the forecast queue, when this line is the turn's first (still
   *  unpartnered) sentence — see `PendingTail` */
  pending?: string[];
}) {
  // The wire form is the terminal's: a `▌ … Ginu` header opens the turn,
  // sentences arrive two-space indented. A header renders as the muted
  // gutter pair; a sentence keeps its indent and gets the karaoke split.
  const header = splitPrefix(text);
  if (header) {
    return (
      <div className={`${BLOCK} pt-xs text-fg-muted`} style={HANG}>
        <span className="font-semibold">▌ {header.label.toLowerCase() === BRAND.name.toLowerCase() ? '' : `${header.label} `}{BRAND.name}</span>
      </div>
    );
  }
  const body = text.replace(/^ {2}/, '');
  const pad = text.startsWith('  ') || !text.startsWith('▌');
  const cut = faintFrom ?? body.length;
  return (
    <div className={BLOCK} style={{ paddingLeft: pad ? '1.4rem' : undefined }}>
      {renderLinkedKaraoke(body, cut, 'line')}
      <PendingTail pending={pending} />
      {interrupted && (
        <span aria-label="you interrupted here" style={{ color: 'var(--you)' }}> ✂</span>
      )}
    </div>
  );
}

/** A run of `claude` sentence lines (the header excluded — that still opens
 *  the turn on its own) reads as one paragraph, not a stack of short lines
 *  with gaps between: each body line arrives two-space indented over the
 *  wire, one per sentence, so this strips that indent per-line and joins
 *  with a single space at the turn's usual 1.4rem pad. `speaking` is the
 *  not-yet-committed tail: appending it here (instead of the caller
 *  rendering a separate VoriLine below) is what keeps a sentence from
 *  visibly jumping off its own line and up into the paragraph the instant
 *  it commits. Its karaoke split only ever touches the appended text —
 *  the committed prefix stays at full strength regardless of `faintFrom`,
 *  since that offset is measured against the speaking text alone. */
function VoriParagraph({ lines, interrupted, speaking, pending }: {
  lines: ConversationLine[];
  interrupted?: boolean;
  speaking?: { text: string; faintFrom?: number };
  /** the forecast queue, folded onto the tail — see `PendingTail` */
  pending?: string[];
}) {
  const committed = lines.map((l) => l.text.replace(/^ {2}/, '')).join(' ');
  const liveBody = speaking ? speaking.text.replace(/^ {2}/, '') : '';
  const cut = speaking ? speaking.faintFrom ?? liveBody.length : 0;
  return (
    <div className={BLOCK} style={{ paddingLeft: '1.4rem' }}>
      {renderLinkedKaraoke(committed, committed.length, 'committed')}
      {speaking && (
        <>
          {' '}
          {renderLinkedKaraoke(liveBody, cut, 'speaking')}
          <PendingTail pending={pending} />
        </>
      )}
      {interrupted && !speaking && (
        <span aria-label="you interrupted here" style={{ color: 'var(--you)' }}> ✂</span>
      )}
    </div>
  );
}

/** A pipe-table header row directly over its `---` separator row. */
const TABLE_RE = /^\s*\|.*\|\s*\n\s*\|?[\s:|-]{3,}\|?\s*$/m;

/** Rejoin sentence lines into one markdown string. A line that itself spans
 *  several rows (a table, a fence — the sentence splitter keeps those whole)
 *  is a block, so it is fenced off with a blank line each side: joined with
 *  a bare `\n`, the next sentence would parse as one more table row. */
export function joinMarkdownLines(texts: string[]): string {
  let out = '';
  texts.forEach((t, i) => {
    if (i > 0) out += t.includes('\n') || texts[i - 1].includes('\n') ? '\n\n' : '\n';
    out += t;
  });
  return out;
}

/** A run of `claude` lines written while the turn was being READ rather
 *  than heard (`markdown: true` on every line — see ConversationLine):
 *  text mode, or the dead-speaker fallback. Unlike `VoriParagraph`, the
 *  lines are rejoined with `\n`, not a space — each was a sentence split
 *  for the (unused, here) word clock, not a paragraph break, so gluing them
 *  back into one markdown string is what lets a heading and the list under
 *  it parse as a heading and a list rather than one run-on line. A real
 *  paragraph break already exists as a separate block: the writer drops a
 *  blank sentence between paragraphs, which `buildBlocks` already turns
 *  into two adjacent blocks with the transcript's own gap between them,
 *  so nothing here has to re-detect it.
 *
 *  Never gets a `speaking`/`pending` tail — a text-mode turn commits whole,
 *  immediately, with nothing left to forecast against (see `mark_spoken`'s
 *  no-cues branch), so there is no karaoke split to fold in here. */
function VoriMarkdownParagraph({ lines }: { lines: ConversationLine[] }) {
  const text = joinMarkdownLines(lines.map((l) => l.text.replace(/^ {2}/, '')));
  return (
    <div className={BLOCK} style={{ paddingLeft: '1.4rem' }}>
      <Suspense fallback={<RenderSkeleton kind="markdown" />}>
        <MarkdownView text={text} narrow />
      </Suspense>
    </div>
  );
}

/** Tool branches keep the terminal's own glyphs; anything ├─/└─/│-shaped
 *  reads as part of the turn rather than a sibling of it. */
const BRANCH = /^\s*[├└│]/;

/** Ginu's turn header (kind `header`, `ui.py:_open_turn`): `▌ ◒‿◒ Ginu`
 *  wire text, same shape `splitPrefix` already parses. Styled — this is
 *  the turn header, not a faint aside — which is what it fell back to
 *  before A2 made `header` a real kind of its own. */
function HeaderRow({ text }: { text: string }) {
  const header = splitPrefix(text);
  const label = header?.label ?? BRAND.name;
  return (
    <div className={`${BLOCK} pt-xs text-fg-muted`} style={HANG}>
      <span className="font-semibold">▌ {label.toLowerCase() === BRAND.name.toLowerCase() ? '' : `${label} `}{BRAND.name}</span>
    </div>
  );
}

/** The one divider between turns: the shared `Divider` in its `row`
 *  placement, inset from the sheet's edges. It is drawn by `withTurnRules`
 *  and nowhere else; the wrapper carries the separator role. */
function RuleRow() {
  return <div className="my-2xs" role="separator"><Divider placement="row" /></div>;
}

/** THE divider rule, in one place: a rule above and below each of the user's turns,
 *  none around Ginu's. Consecutive `you` lines are already one block, so no
 *  line doubles between them. Nothing is drawn before the first block, and a
 *  rule BELOW the user's turn appears only once something follows it (`moreBelow`
 *  covers content rendered after the list: a streaming line, a tool line) —
 *  when the user's turn is the last thing, the composer's own top line is that edge
 *  and a second one would read as a double rule. The wire's `rule` lines are
 *  dropped: they were never sent for history or for typed turns' top edge, so
 *  what shows must not depend on the path a turn arrived by. */
export function withTurnRules(blocks: Block[], moreBelow = false): Block[] {
  const src = blocks.filter((b) => b.type !== 'rule');
  // Only a Ginu item splits the user's turns into separate groups. Anything else
  // between two of the user's turns (interrupt marker, system line, event…) stays
  // visible but is part of the one group: a rule above the whole span, one
  // below it.
  const isGinu = (b: Block) => ['header', 'claude-line', 'claude-para', 'tour', 'component'].includes(b.type);
  const youBetween = (from: number, step: number): boolean => {
    for (let j = from; j >= 0 && j < src.length; j += step) {
      if (src[j].type === 'you') return true;
      if (isGinu(src[j])) return false;
    }
    return false;
  };
  const out: Block[] = [];
  src.forEach((block, i) => {
    const isYou = block.type === 'you';
    if (isYou && i > 0 && !youBetween(i - 1, -1)) out.push({ type: 'rule', key: `rule-above|${block.key}` });
    out.push(block);
    if (isYou && !youBetween(i + 1, 1) && (i < src.length - 1 || moreBelow)) {
      out.push({ type: 'rule', key: `rule-below|${block.key}` });
    }
  });
  // two rules never touch
  return out.filter((b, i) => !(b.type === 'rule' && out[i - 1]?.type === 'rule'));
}

/** A mark (kind `mark`): pause, resume, barge-in, mode switch, presence.
 *  Permanent transcript content, not a toast (`machine-channel.md` §7) —
 *  the interrupted-turn mark in particular stays in the conversation so a
 *  transcript read back later shows where a reply was cut off, rather than
 *  looking like Ginu stopped mid-sentence for no reason. Centred and dim;
 *  "quiet" is a colour choice here, never a fade-out or an expiry.
 *
 *  The plain `mark` kind carries no per-line timestamp on the wire, so
 *  `at` there is the moment the client first saw this row — stamped once
 *  by the caller and stable for as long as the block's key is. The resume
 *  design's three new kinds (§4.1) DO carry a real one; `at` prefers it
 *  when the caller has it (`Conversation`'s block builder passes it
 *  straight through, already converted to milliseconds).
 *  `showTime` is false only for `unanswered` (design table §4.1: "extra:
 *  none" — the user's own words are already the content, a clock adds nothing).
 *  `animate` is true only for the three new kinds (§4.4): the plain `mark`
 *  kind already arrives live, mid-transcript, and gains no new motion. */
function MarkRow({ text, at, showTime = true, animate = false }: {
  text: string;
  at: number;
  showTime?: boolean;
  animate?: boolean;
}) {
  return (
    <div className={`${BLOCK} my-2xs flex items-center justify-center gap-sm text-center text-body text-fg-faint ${animate ? 'vori-mark-enter' : ''}`}>
      <span>{text.replace(/^\s+/, '')}</span>
      {showTime && <span className="text-label">{clockTime(at)}</span>}
    </div>
  );
}

function clockTime(ms: number): string {
  return new Date(ms).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}

/** A single rendered unit of the transcript, after grouping. Every other
 *  kind renders exactly one wire line each; `you` and `claude-para` absorb
 *  a whole run. */
type Block =
  | { type: 'component'; key: string; obj: Component }
  | { type: 'you'; key: string; lines: ConversationLine[] }
  | { type: 'claude-line'; key: string; text: string; interrupted: boolean }
  | { type: 'claude-para'; key: string; lines: ConversationLine[]; lastIndex: number; interrupted: boolean; markdown: boolean }
  | { type: 'header'; key: string; text: string }
  | { type: 'rule'; key: string }
  | { type: 'mark'; key: string; text: string; markKind: LineKind; at?: number }
  | { type: 'event'; key: string; text: string }
  | { type: 'tour'; key: string; text: string }
  | { type: 'system'; key: string; text: string; path?: string; line?: number };

/** resume design §4.1: the three new kinds render through the same
 *  centred row `mark` always has — `markKind` tells the switch below
 *  which of the four it actually is (a divider draws rules instead). */
const MARK_KINDS = new Set<LineKind>(['mark', 'resumed', 'divider', 'unanswered']);

/** Groups consecutive wire lines into the blocks above. A `you` run merges
 *  into one YouGroup (fix: three early-cut sentences used to read as three
 *  of the user's turns); a run of `claude` sentence LINES (a tool-branch line still
 *  breaks it, same as today — `header` is its own real kind now, never
 *  sniffed out of a `claude` line) merges into one paragraph. A blank
 *  sentence body is a real paragraph break — it ends the open run and
 *  starts a fresh one — but renders no block of its own, so it never shows
 *  up as an empty line.
 *
 *  Keys are still built from the same content+occurrence signature as the
 *  old flat map, just chained across a group's lines, so identity survives
 *  the 200-line front-trim exactly as before — an expanded ComponentStub
 *  (which a component line, never grouped, still owns on its own) doesn't
 *  reset just because a run merged around it.
 *
 *  `keyPrefix` (T8) namespaces every key this call produces — history and
 *  live are built by two separate calls (the history segments render
 *  turns the log already closed out; `convo.lines` is still open), and
 *  without a prefix an identical "you"/"claude" body in both would
 *  collide on the same React key. Empty by default so the live call
 *  (and every existing test, which asserts on rendered text, never on
 *  the key itself) is unchanged. */
function buildBlocks(lines: ConversationLine[], keyPrefix = ''): Block[] {
  const keyCounts = new Map<string, number>();
  const keyFor = (line: ConversationLine) => {
    // counted on the SAME 80-character stem the key prints: counting on the full
    // text let two rows sharing a long opening (background task updates) both
    // read "first of their kind" and mint one key
    const stem = `${line.kind}|${line.text.slice(0, 80)}`;
    const seen = keyCounts.get(stem) ?? 0;
    keyCounts.set(stem, seen + 1);
    return `${keyPrefix}${stem}|${seen}`;
  };

  const blocks: Block[] = [];

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const key = keyFor(line);

    // ANY line carrying the raw registry object is a component's history —
    // it never merges into a run either side of it, same as today.
    if (line.component) {
      blocks.push({ type: 'component', key, obj: line.component });
      continue;
    }

    if (line.kind === 'you') {
      const last = blocks[blocks.length - 1];
      if (last?.type === 'you') {
        last.lines.push(line);
        last.key += `,${key}`;
      } else {
        blocks.push({ type: 'you', key, lines: [line] });
      }
      continue;
    }

    if (line.kind === 'header') {
      blocks.push({ type: 'header', key, text: line.text });
      continue;
    }

    // The wire's `rule` is dropped by `withTurnRules` anyway (dividers are
    // drawn client-side), so it must not break a `you` run here either:
    // `you · rule · you` is one block of the user's speech, not two labelled ones.
    if (line.kind === 'rule') continue;

    if (MARK_KINDS.has(line.kind)) {
      blocks.push({ type: 'mark', key, text: line.text, markKind: line.kind, at: line.at });
      continue;
    }

    if (line.kind === 'claude') {
      const isBranch = BRANCH.test(line.text);
      if (isBranch) {
        blocks.push({ type: 'claude-line', key, text: line.text, interrupted: false });
        continue;
      }
      const body = line.text.replace(/^ {2}/, '');
      if (body.trim() === '') {
        // a blank body ends the open paragraph without rendering anything —
        // the next non-blank body line starts a fresh one (the `lastIndex`
        // check below finds no adjacent claude-para to extend, since this
        // index was never attached to one)
        continue;
      }
      // a table in a spoken line is never heard (speech strips it), so it
      // is read: it goes to the markdown renderer like a typed reply
      const markdown = Boolean(line.markdown) || TABLE_RE.test(line.text);
      const last = blocks[blocks.length - 1];
      if (last?.type === 'claude-para' && last.lastIndex === i - 1 && last.markdown === markdown) {
        last.lines.push(line);
        last.key += `,${key}`;
        last.lastIndex = i;
      } else {
        blocks.push({ type: 'claude-para', key, lines: [line], lastIndex: i, interrupted: false, markdown });
      }
      continue;
    }

    if (line.kind === 'event') {
      blocks.push({ type: 'event', key, text: line.text });
      continue;
    }
    // A guided tour's lead (tours decision 2): Ginu's own words, said
    // verbatim, so it reads as a Ginu line — labelled, because it was read
    // from the screen's help, not composed for this conversation.
    if (line.kind === 'tour') {
      blocks.push({ type: 'tour', key, text: line.text });
      continue;
    }
    blocks.push({ type: 'system', key, text: line.text, path: line.path, line: line.line });
  }

  return blocks;
}

/** The transcript's own loader (remote-state-transport design §8.3, the
 *  named L5 case): `conversation` wired but not yet `useReceived` — most
 *  often the window between a reconnect's `resetVersions()` and the fresh
 *  hello landing. Bars in the transcript's own hanging-indent rhythm, never
 *  a blank pane and never "nothing said yet" (the genuinely-empty state,
 *  which IS valid content and stays Conversation's own to render once the
 *  slice has actually arrived with zero lines). */
function TranscriptSkeleton() {
  return (
    <div role="status" aria-label="Loading the conversation"
         className="flex flex-col gap-md px-2xl py-lg">
      {[0, 1, 2].map((i) => (
        <div key={i} className={BLOCK} style={HANG}>
          <Skeleton className="h-3" style={{ width: `${70 - i * 12}%` }} />
        </div>
      ))}
    </div>
  );
}

/** The typed line's local echo (design §8.4): the same muted treatment
 *  `ConnBadge` gives "queued" — this IS a queued request, just one InputRow
 *  already knows the outcome of before the Mac's own patch says so. A
 *  failed one adds the reason and stays until the next send overwrites it;
 *  the text itself is already back in the field by then (InputRow's job). */
function PendingSayRow({ text, failed }: { text: string; failed: string | null }) {
  return (
    <div className={`${BLOCK} pt-xs`} style={HANG}>
      <span className="font-semibold" style={{ color: 'var(--you)' }}>▌ you  </span>
      <span className="text-fg-muted">{text}</span>
      <span className="ml-xs font-mono text-label uppercase text-fg-faint">
        {failed ? `· not sent — ${failed}` : '· sending'}
      </span>
    </div>
  );
}

/** resume design §7.5: one row of the `conversation.history` query's own
 *  response shape — server-rendered already (`vori/ui.py:render_turn_text`),
 *  so the client parses the same `▌ label  text` / `▌ Ginu` grammar it
 *  already parses for a live line, never a second shape invented for
 *  history alone. */
interface HistoryTurn {
  seq: number;
  at: string;
  who: string;
  text: string;
  cut?: boolean;
  /** components shown on this turn that history can still name — today
   *  only stored pages (vori/pages/history.py); absent from an old server */
  components?: Component[];
}

interface HistoryPage {
  conv: string;
  turns: HistoryTurn[];
  has_more: boolean;
  started_at: string;
  ended_at?: string;
}

/** One history turn → the `ConversationLine`s `buildBlocks` already knows
 *  how to group — a `vori` row's rendered text is the turn's WHOLE reply
 *  as one string (`▌ Ginu` header, then `\n`-joined indented sentences,
 *  `render_turn_text`'s own shape, deliberately simpler than the live
 *  streamed form), so it splits back into the same header-then-body lines
 *  a live turn would have produced. */
function turnToLines(turn: HistoryTurn): ConversationLine[] {
  // a component the turn showed comes back as its stub, after the turn
  const stubs = (Array.isArray(turn.components) ? turn.components : [])
    .map((component): ConversationLine => ({ kind: 'system', text: String(component.text ?? ''), component }));
  if (turn.who === 'vori') {
    const [header, ...body] = turn.text.split('\n');
    return [
      { kind: 'header', text: header },
      ...body.map((text): ConversationLine => ({ kind: 'claude', text })),
      ...stubs,
    ];
  }
  if (stubs.length) return [...turnToLines({ ...turn, components: undefined }), ...stubs];
  if (turn.who === 'user') {
    return [{ kind: 'you', text: turn.text }];
  }
  return [{ kind: 'system', text: turn.text }];
}

/** One conversation's page of `conversation.history` (design §4.3, §7.5),
 *  with its own `show earlier` paging. Plain `connection.query` rather
 *  than `useServerQuery`/react-query: paging here PREPENDS an older page
 *  onto what is already on screen, which react-query's per-key cache has
 *  no native way to express — each older page has a different
 *  `before_seq`, so it would be a different cache entry, not an update to
 *  this one.
 *
 *  `lazy` (§5): the phone fetches the CURRENT conversation eagerly, same
 *  as desktop, but the PREVIOUS one only on the first tap of its own
 *  `show earlier` — relay bytes not everyone reading this screen is
 *  paying for. `showEarlier` (not just `hasMore`) covers both: before the
 *  first fetch it is unknown whether there's more, so the link stays up
 *  to let that first fetch happen at all. */
function useHistorySegment(convId: string, opts: { lazy?: boolean } = {}) {
  const [turns, setTurns] = useState<HistoryTurn[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [endedAt, setEndedAt] = useState<string | undefined>(undefined);
  const [loading, setLoading] = useState(false);
  const [fetched, setFetched] = useState(false);
  const live = useLive((s) => s.conn === 'live');
  // the wired-registry rule (`useServerQuery`'s own gate): an old backend
  // that never claims `conversation.history` must not have this hook spin
  // forever waiting for a reply that's never coming.
  const served = useWiredStore((s) => s.queries?.has('conversation.history') ?? false);
  const convRef = useRef(convId);

  useEffect(() => {
    convRef.current = convId;
    setTurns([]);
    setHasMore(false);
    setEndedAt(undefined);
    setFetched(false);
  }, [convId]);

  const fetchPage = useCallback((beforeSeq?: number) => {
    if (!convId) return Promise.resolve();
    setLoading(true);
    const params = beforeSeq !== undefined
      ? { conv: convId, before_seq: beforeSeq } : { conv: convId };
    return connection.query<HistoryPage>('conversation.history', params)
      .then((page) => {
        if (convRef.current !== convId) return;
        setTurns((cur) => (beforeSeq !== undefined ? [...page.turns, ...cur] : page.turns));
        setHasMore(page.has_more);
        setEndedAt(page.ended_at);
        setFetched(true);
      })
      .catch(() => setFetched(true))
      .finally(() => setLoading(false));
  }, [convId]);

  useEffect(() => {
    if (!convId || opts.lazy || fetched || !live || !served) return;
    fetchPage();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [convId, opts.lazy, fetched, live, served]);

  const loadEarlier = useCallback(
    () => fetchPage(turns.length ? turns[0].seq : undefined),
    [fetchPage, turns],
  );

  return {
    turns, hasMore, endedAt, loading,
    showEarlier: Boolean(convId) && served && (!fetched || hasMore),
    loadEarlier,
  };
}

/** design §4.3: `show earlier`, at the top of each conversation's own
 *  rendered segment — visible while there is more to load, OR (the lazy
 *  phone case) before the first fetch has even happened. */
function ShowEarlierLink({ onClick, loading }: { onClick: () => void; loading: boolean }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={loading}
      className={`${BLOCK} self-start py-2xs font-mono text-label text-fg-faint transition hover:text-fg-muted disabled:opacity-60`}
    >
      {loading ? 'loading…' : 'show earlier'}
    </button>
  );
}

/** Only mounted when there is something earlier, so the router hook is not
 *  needed by a conversation that has none. */
function HistoryButton() {
  const navigate = useNavigate();
  return (
    <Button
      variant="ghost"
      size="compact"
      onClick={() => navigate('/memory?tab=sessions')}
      aria-label="Past conversations"
      title="Past conversations"
      className="hidden items-center gap-xs md:inline-flex"
    >
      <History size={ICON.inline} aria-hidden />
      History
    </Button>
  );
}

/** design §4.2: the slim row above the transcript — present once a
 *  session has started (`Conversation` only ever mounts then; the
 *  landing is a different component). `History` is a button to Memory → Sessions,
 *  hidden on the phone (Memory itself is `phone: false`, nav.tsx) and
 *  when there is nothing earlier at all — no previous conversation AND
 *  nothing yet in this one's own history, the honest proxy for "first run
 *  ever" available without a dedicated backend signal. `New`
 *  fires the act `conversation.fresh`; `freshPending` is local state, set
 *  on click and cleared the moment the conversation id actually changes
 *  (the conversation turning over) or the act comes back not-ok — the server holds
 *  no wire field for "a reset is queued" for this to read instead. */
function ConversationHeaderRow({ hasEarlier, find }: { hasEarlier: boolean; find: FindPanel }) {
  const [pending, setPending] = useState(false);
  const convId = useConversation((s) => s.data.conversation?.id);
  const prevConvId = useRef(convId);
  useEffect(() => {
    if (convId !== prevConvId.current) {
      prevConvId.current = convId;
      setPending(false);
    }
  }, [convId]);

  const onNewConversation = () => {
    setPending(true);
    connection.command('conversation.fresh', {}, (ok) => {
      if (!ok) setPending(false);
    });
  };

  return (
    <PaneHeader>
      {hasEarlier && (
        <HistoryButton />
      )}
      <div className="ml-auto flex items-center gap-sm">
        <Button
          variant="ghost"
          size="compact"
          onClick={onNewConversation}
          disabled={pending}
          aria-label="Start a new conversation"
          title="Start a new conversation"
          className="inline-flex items-center gap-xs"
        >
          <Plus size={ICON.inline} aria-hidden />
          New
        </Button>
        <Divider placement="bar" />
        <FindButton panel={find} label="find in conversation" />
      </div>
    </PaneHeader>
  );
}

/** The lines of the conversation now in progress: those after the last
 *  `divider` mark. A divider is a new conversation — the panel starts blank
 *  there rather than drawing the old turns above a rule. */
function afterLastDivider<T extends { kind: string }>(lines: T[]): T[] {
  for (let i = lines.length - 1; i >= 0; i--) {
    if (lines[i].kind === 'divider') return lines.slice(i + 1);
  }
  return lines;
}

export function Conversation() {
  const received = useReceived('conversation');
  // F8: down, the transcript is the last thing the phone knew — greyed.
  const reconnecting = useLive((s) => s.conn === 'reconnecting');
  const convo = useConversation((s) => s.data);
  const pending = usePendingSay((s) => s.pending);
  // Reconciliation (design §8.4): a NEWLY appended `you` line whose text
  // matches the pending one IS that line — the pending echo steps aside for
  // the real one rather than doubling it. Only lines that arrived since the
  // last check are considered, so an unrelated older `you` line already in
  // the transcript (an identical turn said twice, a while apart) never
  // falsely resolves a fresh pending one.
  const seenLines = useRef<ConvoLine[]>([]);
  useEffect(() => {
    const from = firstNewLine(seenLines.current, convo.lines);
    seenLines.current = convo.lines;
    if (!pending || pending.failed) return;
    for (let i = from; i < convo.lines.length; i++) {
      const line = convo.lines[i];
      if (line.kind !== 'you') continue;
      const body = splitPrefix(line.text)?.body ?? line.text;
      if (body.trim() === pending.text.trim()) {
        usePendingSay.getState().resolve(pending.rid);
        break;
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [convo.lines, pending]);
  const scroller = useRef<HTMLDivElement | null>(null);
  // find searches the scroller, which only exists once the transcript has
  // arrived — an element in state, so the bar attaches when it appears
  const [scrollerEl, setScrollerEl] = useState<HTMLDivElement | null>(null);
  const attachScroller = useCallback((node: HTMLDivElement | null) => {
    scroller.current = node;
    setScrollerEl(node);
  }, []);
  const rootEl = useRef<HTMLDivElement | null>(null);
  // Pinned to the bottom by default, and UNPINNED the moment the user scrolls up
  // to read back: a transcript that yanks you to the end mid-sentence is
  // worse than one that never follows. Scrolling back down re-pins.
  const pinned = useRef(true);

  // What actually scrolls: this column, on every breakpoint. On a phone
  // it sits in Home's first swipe pane (mobile-view task 12), a
  // fixed-height flex box exactly like the desktop column, so the same
  // pin/unpin/jump logic serves both — the page-scroll variant task 3
  // added had nowhere left to attach and is gone.
  const scrollEl = () => scroller.current;
  /** px between the end and the bottom of what's visible (0 = pinned) */
  const fromEnd = (el: HTMLElement) => el.scrollHeight - el.scrollTop - el.clientHeight;
  const toEnd = (el: HTMLElement) => { el.scrollTop = el.scrollHeight; };

  // Line count and the speaking text are not enough to notice new content.
  // Lines are patched IN PLACE while a turn streams, so the array keeps its
  // length while its text grows; a component stub expanding, or a long line
  // reflowing on a resize, changes height with no store change at all. Watch
  // the DOM for the height change instead of guessing at the state that
  // caused it.
  //
  // Keyed on the scroller ELEMENT, not on mount: until the first snapshot
  // arrives the skeleton renders and there is no scroller, so an effect that
  // ran once at mount found nothing to watch and the transcript opened wherever
  // the browser left it.
  useEffect(() => {
    const el = scrollerEl;
    if (!el) return;
    const pin = () => {
      if (pinned.current) toEnd(el);
    };
    pin();
    const obs = new MutationObserver(pin);
    obs.observe(el, { childList: true, subtree: true, characterData: true });
    // The composer under this column grows with its text, which shrinks the
    // scroller without touching its content: keep the newest line in view.
    const size = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(pin);
    size?.observe(el);
    return () => { obs.disconnect(); size?.disconnect(); };
  }, [scrollerEl]);

  // `pinned` is a ref because the observer reads it on every mutation and
  // must not re-render to do so. The jump button needs the same fact as
  // STATE so it can appear — hence both, written in the one place.
  const [away, setAway] = useState(false);

  // Every fresh view of the transcript starts at the newest message: first
  // opening, and each (re)connect. History then arrives in pages after that
  // (replay, `conversation.history`), and each page changes the height while
  // the browser may emit scroll events of its own — so until the person
  // actually touches the scroller (`settled` false) a scroll event never
  // unpins. Only a gesture of theirs does.
  const settled = useRef(false);
  const repin = () => {
    pinned.current = true;
    settled.current = false;
    setAway(false);
    const el = scroller.current;
    if (el) toEnd(el);
  };
  const conn = useLive((s) => s.conn);
  const lastConn = useRef(conn);
  useEffect(() => {
    const was = lastConn.current;
    lastConn.current = conn;
    if (conn === 'live' && was !== 'live') repin();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conn]);
  // the first snapshot (or a new scroller) is a first opening too
  useEffect(() => {
    if (scrollerEl) repin();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scrollerEl]);
  const onGesture = () => { settled.current = true; };

  // A little slack: sub-pixel layout means scrollTop almost never lands
  // exactly on scrollHeight - clientHeight, and one stray pixel must not
  // read as "the user scrolled away". The button waits until the user is well clear —
  // flickering it in and out over a few pixels of scroll is worse than not
  // having it at all.
  const onScroll = () => {
    const el = scrollEl();
    if (!el) return;
    const fromBottom = fromEnd(el);
    // before any gesture this scroll is ours or the layout's, not theirs
    if (!settled.current) return;
    pinned.current = fromBottom > -2 && fromBottom < 24;
    setAway(fromBottom > 240);
  };

  // Instant, not smoothed. This is the "get me back" gesture, and over a
  // long transcript a smooth scroll is just a wait with a nicer name.
  const toBottom = () => {
    const el = scrollEl();
    if (!el) return;
    toEnd(el);
    pinned.current = true;
    setAway(false);
  };
  // the phone's voice strip scrolls here when tapped on Home; always the
  // latest closure, released when this conversation goes away
  const toBottomRef = useRef(toBottom);
  toBottomRef.current = toBottom;
  const registerToEnd = useConversationScroll((s) => s.register);
  const unregisterToEnd = useConversationScroll((s) => s.unregister);
  useEffect(() => {
    const fn = () => toBottomRef.current();
    registerToEnd(fn);
    return () => unregisterToEnd(fn);
  }, [registerToEnd, unregisterToEnd]);

  // Find in this conversation (search design §4.1/§4.3). Opening it unpins:
  // a streaming reply must not scroll the match away, and closing does not
  // re-pin — the jump-to-latest button does that. The region is Home's whole
  // conversation column, composer included, so the key works from there too.
  const findPanel = useFindPanel({
    root: scrollerEl,
    region: () => rootEl.current?.closest('[data-home-convo]') ?? rootEl.current,
    onOpen: () => { pinned.current = false; },
  });

  // Marks carry no per-line time on the wire (see `MarkRow`) — stamped
  // once, client-side, the first time each mark's stable key is seen, and
  // kept in this ref for the component's lifetime so a re-render never
  // redraws the clock.
  const markTimes = useRef(new Map<string, number>());
  const markTimeFor = (key: string) => {
    const map = markTimes.current;
    let t = map.get(key);
    if (t === undefined) {
      t = Date.now();
      map.set(key, t);
    }
    return t;
  };

  const speakingText = convo.speaking.text ?? '';
  const chars = useKaraokeChars(speakingText, convo.speaking.cues, convo.speaking.n);
  // A fresh canvas: everything up to the last `divider` belongs to a
  // conversation that ended there, so it is not drawn at all (and nor is the
  // divider). It stays on disk and in Memory → Sessions.
  const liveLines = afterLastDivider(convo.lines);
  // Dividers are drawn client-side by `withTurnRules` over history + live
  // as ONE sequence (below); the wire's own `rule` lines are discarded.
  const liveRaw = buildBlocks(liveLines);
  const lastRaw = liveRaw[liveRaw.length - 1];
  // the live sentence folds into the last paragraph rather than getting its
  // own line below it — see VoriParagraph's doc comment for why
  const appendSpeaking = Boolean(speakingText) && lastRaw?.type === 'claude-para';

  function renderBlock(block: Block, opts: { speaking?: { text: string; faintFrom?: number }; pending?: string[] } = {}) {
    switch (block.type) {
      case 'component':
        return <ComponentStub key={block.key} obj={block.obj} />;
      case 'you':
        return <YouGroup key={block.key} lines={block.lines} />;
      case 'claude-line':
        return <VoriLine key={block.key} text={block.text} interrupted={block.interrupted} />;
      case 'claude-para':
        return block.markdown ? (
          <VoriMarkdownParagraph key={block.key} lines={block.lines} />
        ) : (
          <VoriParagraph
            key={block.key}
            lines={block.lines}
            interrupted={block.interrupted}
            speaking={opts.speaking}
            pending={opts.pending}
          />
        );
      case 'header':
        return <HeaderRow key={block.key} text={block.text} />;
      case 'rule':
        return <RuleRow key={block.key} />;
      case 'mark':
        return (
          <MarkRow
            key={block.key}
            text={block.text}
            at={block.at !== undefined ? block.at * 1000 : markTimeFor(block.key)}
            showTime={block.markKind !== 'unanswered'}
            animate={block.markKind !== 'mark'}
          />
        );
      case 'event':
        return (
          <div key={block.key} className={`${BLOCK} text-body text-fg-faint`} style={HANG}>
            {BRANCH.test(block.text) ? block.text : `◦ ${block.text}`}
          </div>
        );
      case 'tour':
        return (
          <div key={block.key} className={`${BLOCK} text-body text-fg`} style={HANG} data-line-kind="tour">
            <span className="mr-sm font-mono text-label uppercase text-fg-faint">tour</span>{block.text}
          </div>
        );
      default: // system
        return (
          <SystemLine key={block.key} text={block.text} path={block.path} line={block.line}
            className={`${BLOCK} text-body text-fg-faint`} style={HANG} />
        );
    }
  }

  // -- history (design §4.3): the current conversation's own tail, and the
  // one before it, seamed onto the live buffer by `seq` -------------------
  const conversationMeta = convo.conversation;
  const currentConvId = conversationMeta?.id ?? '';
  const previousConvId = conversationMeta?.previous?.id ?? '';
  const currentHist = useHistorySegment(currentConvId);

  // The seam, exact by construction (§4.3): a logged turn's opening
  // `you`/`header` line is retroactively tagged with the same `seq` its
  // row in the log carries (`VoiceSession._tag_live_seq`). Any history
  // turn at or past the smallest tagged seq already live is guaranteed to
  // be the very same turn already on screen below — never a heuristic,
  // never a text match, just the one number both sides agree on.
  const liveSeqs = liveLines
    .map((l) => l.seq)
    .filter((s): s is number => s !== undefined);
  const minLiveSeq = liveSeqs.length ? Math.min(...liveSeqs) : Infinity;
  const currentHistTurns = currentHist.turns.filter((t) => t.seq < minLiveSeq);

  const histBuilt = buildBlocks(currentHistTurns.flatMap(turnToLines), 'cur-hist-');
  // History and live are built apart; if the user's speech runs across the seam it
  // is still one block under one label (display only — the records stay put).
  const seamHist = histBuilt[histBuilt.length - 1];
  if (seamHist?.type === 'you' && liveRaw[0]?.type === 'you') {
    const joined = liveRaw.shift() as Extract<Block, { type: 'you' }>;
    histBuilt[histBuilt.length - 1] = {
      ...seamHist, lines: [...seamHist.lines, ...joined.lines], key: `${seamHist.key},${joined.key}`,
    };
  }
  // one rule over history then live: the first live turn gets its divider
  // from whatever history sits above it, and sequential processing means the
  // history part is an exact prefix of the whole
  // content drawn after the block list that makes a trailing user turn "not last"
  const moreBelow = (Boolean(speakingText) && !appendSpeaking)
    || (convo.turn_active && convo.turn_tools.length > 0);
  const allBlocks = withTurnRules([...histBuilt, ...liveRaw], moreBelow);
  const histLen = withTurnRules(histBuilt, liveRaw.length > 0 || moreBelow).length;
  const currentHistBlocks = allBlocks.slice(0, histLen);
  const blocks = allBlocks.slice(histLen);
  const lastBlock = lastRaw ? blocks[blocks.length - 1] : undefined;

  const hasEarlier = Boolean(previousConvId) || currentHist.turns.length > 0 || currentHist.hasMore;

  // `show earlier` (§4.3): prepend one page, then compensate `scrollTop`
  // by exactly the height the new rows added so the row under the pointer
  // doesn't move. Captured on click (before the fetch resolves and React
  // re-renders with the new rows) and applied in the very next layout
  // effect — the one point after the DOM reflects the prepended content
  // but before the browser paints it.
  const scrollFix = useRef<number | null>(null);
  const handleShowEarlier = (loadEarlier: () => void) => {
    const el = scroller.current;
    if (el) scrollFix.current = el.scrollHeight;
    loadEarlier();
  };
  useLayoutEffect(() => {
    const el = scroller.current;
    if (el && scrollFix.current !== null) {
      el.scrollTop += el.scrollHeight - scrollFix.current;
      scrollFix.current = null;
    }
  });

  // this column fills its parent and scrolls inside itself — on a desk
  // and, since task 12, in the phone's first pane alike. `overflow-x-hidden`
  // is the backstop, not the fix: every block's own `min-w-0 break-words`
  // (BLOCK, above) is what actually keeps nothing wider than the pane —
  // this just guarantees the phone's horizontal swipe (PaneSwipe, task 12)
  // is never stolen by a block that slips past it.
  const fill = 'vori-bounce min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden';

  if (!received) return <TranscriptSkeleton />;

  return (
    <div ref={rootEl} data-key-scope="conversation" data-greyed={reconnecting ? 'true' : undefined} tabIndex={-1} className={`relative flex min-h-0 min-w-0 flex-1 flex-col transition-opacity focus:outline-none${reconnecting ? ' opacity-50' : ''}`}>
      <ConversationHeaderRow hasEarlier={hasEarlier} find={findPanel} />
      <FindBar
        panel={findPanel}
        label="find in conversation"
        note={
          <>
            loaded messages only ·{' '}
            <button
              type="button"
              onClick={() => { findPanel.close(); useSearchUi.getState().openSearch(findPanel.find.query); }}
              className="underline transition hover:text-fg"
            >
              search everything
            </button>
          </>
        }
      />
      <div
        ref={attachScroller}
        data-search-root="conversation"
        onScroll={onScroll}
        onWheel={onGesture}
        onTouchStart={onGesture}
        onPointerDown={onGesture}
        onKeyDown={onGesture}
        // the transcript is the app's reference reading surface: the body
        // role's 13px/1.6 is defined FROM what this renders at, so it says
        // text-body and nothing else (frontend-arch §5.5)
        className={`flex flex-col gap-3xs px-2xl pb-sm pt-lg font-mono text-body ${fill}`}
      >
        {currentConvId && (currentHist.showEarlier || currentHistBlocks.length > 0) && (
          <>
            {currentHist.showEarlier && (
              <ShowEarlierLink
                loading={currentHist.loading}
                onClick={() => handleShowEarlier(currentHist.loadEarlier)}
              />
            )}
            {currentHistBlocks.map((block) => renderBlock(block))}
          </>
        )}

        {blocks.map((block) => renderBlock(block, {
          speaking: appendSpeaking && block === lastBlock ? { text: speakingText, faintFrom: chars } : undefined,
          pending: appendSpeaking && block === lastBlock ? convo.pending : undefined,
        }))}

        {!appendSpeaking && speakingText && (
          <VoriLine text={speakingText} faintFrom={chars} pending={convo.pending} />
        )}

        {convo.turn_active && convo.turn_tools.length > 0 && (
          <div data-testid="turn-tool" className={`${BLOCK} truncate text-body`}
               style={{ color: 'var(--thinking)', paddingLeft: '1.4rem' }}>
            {sentenceCase(convo.turn_tools[convo.turn_tools.length - 1])}
          </div>
        )}

        {pending && allBlocks.length > 0 && allBlocks[allBlocks.length - 1].type !== 'you' && <RuleRow />}
        {pending && <PendingSayRow text={pending.text} failed={pending.failed} />}
      </div>

      {away && (
        <button
          onClick={toBottom}
          aria-label="jump to the latest"
          className="absolute bottom-3 right-6 flex items-center gap-xs rounded-sm border border-edge bg-raised px-sm py-xs font-mono text-label text-fg shadow-elev-raised"
        >
          <ArrowDown size={ICON.inline} strokeWidth={1.5} />
          latest
        </button>
      )}
    </div>
  );
}

/** the backend phrases a tool label for speech (lower case); on screen it is a sentence */
export function sentenceCase(label: string): string {
  return label.charAt(0).toUpperCase() + label.slice(1);
}
