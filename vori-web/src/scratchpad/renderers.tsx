import { Card } from '../components/Card';
import { Button } from '../components/Button';
import { Skeleton } from '../components/SurfaceSkeleton';
import { PendingButton } from '../components/PendingButton';
import { onExternalLinkClick } from '../app/externalLinks';
/**
 * The scratchpad content vocabulary (scratchpad addendum §1): the typed
 * components from vori/components.py's VOCABULARY. Every renderer has a
 * skeleton in bg-raised and falls back to the text form on failure — a
 * failed render is not an error state, the content still arrives.
 */

import {
  Component as ReactComponent, Suspense, lazy, useEffect, useRef, useState,
} from 'react';
import type { ReactNode } from 'react';
import { Check, Copy } from 'lucide-react';
import type { Component } from 'vori-types';
import { useView } from '../store/view';
import { useConversation } from '../store/slices';
import { firstNewLine } from '../store/convoLines';
import { sayTyped } from '../store/sayTyped';
import { isSafeUrl } from './safeUrl';
import { usePadScope } from './padEngage';
import { ImageView } from './ImageView';
import { ICON } from '../components/icons'
import { ROW_RULE } from '../components/Divider';

export function RenderSkeleton({ kind }: { kind: string }) {
  // roughly the geometry of what is coming; at most a very slow shimmer
  const rows = kind === 'table' ? 5 : kind === 'diff' ? 8 : 3;
  return (
    <div className="flex flex-col gap-sm rounded-md bg-raised p-lg">
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} tone="on-raised" className="h-3" style={{ width: `${90 - (i % 3) * 18}%` }} />
      ))}
    </div>
  );
}

function TextFallback({ obj }: { obj: Component }) {
  return (
    <pre className="overflow-x-auto whitespace-pre-wrap rounded-md bg-raised p-lg font-mono text-body text-fg-muted">
      {typeof obj.text === 'string' ? obj.text : JSON.stringify(obj, null, 2)}
    </pre>
  );
}

const Mermaid = lazy(() => import('./Mermaid'));
/** The surface sandbox, lazily — a scratchpad that never renders a surface
 *  should not pay for the token list or the frame host (same reason Mermaid
 *  is lazy). */
const SurfaceFrame = lazy(() => import('../extensions/surfaces/SurfaceFrame'));
/** A stored page (htmlpad design; all page code lives in `src/pages/`). */
const PageFrame = lazy(() => import('../pages/PageFrame'));
const Player = lazy(() => import('../pages/Player'));
/** A recording with a scene cut plays as a 16:9 video (pages/video). */
const VideoPage = lazy(() => import('../pages/video/VideoPage'));

function Diagram({ obj }: { obj: Component }) {
  let text = String(obj.text ?? '');
  // the terminal contract: `boxes` labels joined by arrows
  // (vori/components.py _draw_flow). The browser speaks Mermaid, so a
  // boxes payload synthesises a flowchart instead of dumping JSON.
  const boxes = Array.isArray(obj.boxes) ? obj.boxes.slice(0, 4).map(String) : [];
  if (!text.trim() && boxes.length) {
    const nodes = boxes.map((b, i) => `  b${i}["${b.replace(/"/g, "'")}"]`);
    const edges = boxes.slice(1).map((_, i) => `  b${i} --> b${i + 1}`);
    text = ['flowchart LR', ...nodes, ...edges].join('\n');
  }
  // No allowlist. `diagram` MEANS Mermaid, so hand Mermaid anything with a
  // body and let it judge: it already falls back to showing the attempted
  // source with the reason it refused, so a bad source costs a skeleton
  // frame, not a broken pane. The list this replaced named eight types and
  // silently dumped the rest as raw source — xychart-beta among them —
  // which is a maintenance debt that comes due every time Mermaid ships a
  // diagram type.
  if (text.trim()) {
    return (
      <Suspense fallback={<RenderSkeleton kind="diagram" />}>
        <Mermaid source={text} title={obj.title ? String(obj.title) : undefined} />
      </Suspense>
    );
  }
  return <TextFallback obj={obj} />;
}

/** The words a click sends: the key and label, as the user would have typed them. */
export function choiceAnswer(key: string, label: string): string {
  return label ? `${key} — ${label}` : key;
}

/**
 * The one choice surface. Three modes:
 *  - read-only (default): answered by voice or typing, never by clicking here.
 *  - `onSelect`: every option is a button and the caller gets `opt.id` back,
 *    or the option's own `key` when it declared no `id` (packsui's install
 *    dedup ask, reusing this component rather than a second question UI).
 *  - `live`: the choice came from the live conversation, so a click submits
 *    the answer through the typed-input path (`sayTyped`). Whichever answer
 *    arrives first wins: a voice or typed answer closes the card, and a
 *    click after that does nothing.
 * An option may carry a `detail`, one or two lines drawn as a card under
 * its label.
 */
export function Choice({ obj, onSelect, live = false }: {
  obj: Component; onSelect?: (id: string) => void; live?: boolean;
}) {
  const options = Array.isArray(obj.options) ? obj.options : [];
  const clickable = Boolean(onSelect) || live;
  // live mode: which option is in flight, which one landed, and whether
  // the conversation moved on without a click
  const [sending, setSending] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string | null>(null);
  const [answeredElsewhere, setAnsweredElsewhere] = useState(false);
  const closed = chosen !== null || answeredElsewhere;
  useEffect(() => {
    if (!live) return;
    let prev = useConversation.getState().data.lines;
    return useConversation.subscribe((s) => {
      const next = s.data.lines;
      if (next === prev) return;
      for (let i = firstNewLine(prev, next); i < next.length; i++) {
        if (next[i].kind === 'you') setAnsweredElsewhere(true);
      }
      prev = next;
    });
  }, [live]);

  const submit = (key: string, label: string) => {
    if (closed || sending !== null) return undefined;
    setSending(key);
    return new Promise<void>((resolve) => {
      sayTyped(choiceAnswer(key, label), (ok) => {
        setSending(null);
        if (ok) setChosen(key);
        resolve();
      });
    });
  };

  return (
    <Card dense className="flex flex-col gap-sm">
      {obj.question ? <div className="text-body text-fg">{String(obj.question)}</div> : null}
      {options.map((o, i) => {
        const opt = o as Record<string, unknown>;
        const key = String(opt.key ?? String.fromCharCode(65 + i));
        const label = String(opt.label ?? '');
        const detail = typeof opt.detail === 'string' && opt.detail.trim() ? opt.detail : '';
        const rowContent = (
          <>
            <span className="flex items-baseline gap-md">
              <span className="font-mono text-body text-fg">{key}</span>
              <span className="text-body text-fg-muted">{label}</span>
            </span>
            {detail ? <span className="text-label text-fg-faint">{detail}</span> : null}
          </>
        );
        const row = 'flex flex-col gap-2xs rounded-sm bg-sunken px-md py-sm text-left';
        if (live) {
          const picked = chosen === key;
          return (
            <PendingButton
              key={i}
              type="button"
              pending={sending === key}
              disabled={closed || (sending !== null && sending !== key)}
              aria-pressed={picked}
              onClick={() => submit(key, label)}
              className={`${row} min-h-11 transition hover:bg-hover disabled:cursor-default ${
                picked ? 'vori-selection' : ''
              } ${closed && !picked ? 'opacity-50' : ''}`}
            >
              {rowContent}
            </PendingButton>
          );
        }
        return onSelect ? (
          <button
            key={i}
            type="button"
            onClick={() => onSelect(String(opt.id ?? key))}
            className={`${row} transition hover:bg-hover`}
          >
            {rowContent}
          </button>
        ) : (
          <div key={i} className={row}>
            {rowContent}
          </div>
        );
      })}
      {!clickable && <div className="text-body text-fg-faint">answer by voice, or type it</div>}
    </Card>
  );
}

/** A list item is a string, or `{title, caption?}`. Anything else shows as
 *  JSON text — never `[object Object]`. */
function ListItem({ item }: { item: unknown }) {
  if (item && typeof item === 'object' && !Array.isArray(item)
    && typeof (item as { title?: unknown }).title === 'string') {
    const { title, caption } = item as { title: string; caption?: unknown };
    return (
      <>
        <span className="font-semibold text-fg">{title}</span>
        {typeof caption === 'string' && caption ? (
          <span className="block text-label text-fg-muted">{caption}</span>
        ) : null}
      </>
    );
  }
  if (item && typeof item === 'object') return <>{JSON.stringify(item)}</>;
  return <>{String(item)}</>;
}

function DiffView({ obj }: { obj: Component }) {
  const lines = String(obj.text ?? '').split('\n');
  return (
    <pre className="overflow-x-auto rounded-md bg-raised p-lg font-mono text-body">
      {lines.map((l, i) => (
        <div
          key={i}
          style={{
            color: l.startsWith('+') ? 'var(--ok)' : l.startsWith('-') ? 'var(--error)' : 'var(--fg-muted)',
          }}
        >
          {l || ' '}
        </div>
      ))}
    </pre>
  );
}

function TableView({ obj }: { obj: Component }) {
  const columns = Array.isArray(obj.columns) ? (obj.columns as string[]) : [];
  const rows = Array.isArray(obj.rows) ? (obj.rows as Array<Array<string | number>>) : [];
  if (!columns.length) return <TextFallback obj={obj} />;
  return (
    // The scroller is this wrapper, not the pad: `max-w-full` + `min-w-0` pin
    // it to the pane width so a wide table scrolls here (thin app-wide bar)
    // instead of being clipped by an ancestor. Header and body are ONE table,
    // so they scroll together and columns stay aligned. `w-max min-w-full`
    // lets columns take their natural width up to the cell cap below.
    <div data-testid="table-scroll" className="max-w-full min-w-0 overflow-x-auto rounded-md border border-line">
      <table className="w-max min-w-full text-body">
        <thead>
          <tr className="border-b border-line">
            {columns.map((c) => (
              <th key={c} className="px-md py-sm text-left align-top text-body font-semibold text-fg">{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-b border-line last:border-0">
              {r.map((cell, j) => (
                <td key={j} className="min-w-[8ch] max-w-[40ch] whitespace-normal break-words px-md py-sm align-top text-fg-muted first:text-fg">{String(cell)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function QrView({ obj }: { obj: Component }) {
  const url = String(obj.url ?? '');
  const canvas = useRef<HTMLCanvasElement>(null);
  const [failed, setFailed] = useState(false);
  const theme = useView((s) => s.resolvedTheme); // redraw in the new palette
  const scope = usePadScope(); // and in the pad's
  const safe = isSafeUrl(url); // non-http(s): no QR, no link — inert text only

  useEffect(() => {
    if (!safe) return;
    let cancelled = false;
    (async () => {
      try {
        const QR = (await import('qrcode')).default;
        if (cancelled || !canvas.current) return;
        // the canvas's own host, not the root: inside a paper pad the root
        // still holds the app's palette (padEngage.ts)
        const css = getComputedStyle(canvas.current);
        await QR.toCanvas(canvas.current, url, {
          margin: 4, // the QR standard's own quiet zone
          width: 192,
          color: {
            dark: css.getPropertyValue('--fg').trim(),
            light: css.getPropertyValue('--bg-sheet').trim(),
          },
        });
      } catch {
        if (!cancelled) setFailed(true);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [url, theme, scope, safe]);

  return (
    <Card dense className="flex flex-col items-start gap-sm">
      <span className="font-mono text-label uppercase text-fg-faint">qr</span>
      {safe && !failed && <canvas ref={canvas} className="rounded-sm" />}
      {safe ? (
        <a className="font-mono text-body" style={{ color: 'var(--listening)' }} href={url}>
          {url}
        </a>
      ) : (
        <span className="font-mono text-body text-fg-muted">{url}</span>
      )}
    </Card>
  );
}

/** A single link worth its own pane rather than a passing mention (§5.2's
 *  cousin: qr is a scan target, this is a click-or-copy one). The URL
 *  itself opens externally the same way MarkdownView's own link renderer
 *  does — WKWebView drops target=_blank, so in the desktop shell the click
 *  goes to the `open_external_url` command (app/externalLinks.ts) — and the copy button beside it is the one place a
 *  scratchpad component owns its own clipboard affordance rather than
 *  falling back to "copy the raw source" for the whole pane. */
function LinkView({ obj }: { obj: Component }) {
  const url = String(obj.url ?? '');
  const safe = isSafeUrl(url);
  const [copied, setCopied] = useState(false);
  const doCopy = async () => {
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard refused (permissions) — the button just stays put */
    }
  };
  return (
    <Card dense className="flex min-w-0 items-center gap-sm">
      {safe ? (
        <a
          href={url}
          target="_blank"
          rel="noreferrer"
          onClick={onExternalLinkClick}
          className="min-w-0 flex-1 truncate font-mono text-body underline decoration-fg-faint underline-offset-2 hover:decoration-fg"
          style={{ color: 'var(--listening)' }}
        >
          {url}
        </a>
      ) : (
        <span className="min-w-0 flex-1 truncate font-mono text-body text-fg-muted">{url}</span>
      )}
      <Button
        type="button"
        variant="ghost"
        size="compact"
        aria-label={copied ? 'copied' : 'copy link'}
        onClick={doCopy}
        className="inline-flex shrink-0 items-center gap-xs !border-0"
        style={copied ? { color: 'var(--ok)' } : undefined}
      >
        {copied ? <Check size={ICON.inline} strokeWidth={1.5} /> : <Copy size={ICON.inline} strokeWidth={1.5} />}
        {copied ? 'copied' : 'copy'}
      </Button>
    </Card>
  );
}

/** The per-block copy affordance a fenced code block (MarkdownView's `pre`
 *  override) and this file's own `code` component both need: same
 *  Copy/Check icons and copy→copied state as LinkView's button above, but
 *  pinned to the block's own top-right corner (`absolute`, inside a
 *  `relative` wrapper) rather than sitting inline, so it never adds to the
 *  block's own height — a fence can sit anywhere in a long markdown push
 *  and its copy button costs no layout. `aria-label` stays the fixed
 *  'copy code' throughout (unlike the link button's, which itself becomes
 *  'copied') since this one's identity is which block it belongs to, not
 *  its momentary state. */
export function CodeBlockCopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const doCopy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard refused (permissions) — the button just stays put */
    }
  };
  return (
    <button
      type="button"
      aria-label="copy code"
      title={copied ? 'Copied' : 'Copy code'}
      onClick={doCopy}
      className="absolute inline-flex items-center justify-center rounded-sm bg-raised p-3xs text-fg-faint transition-colors duration-micro ease-enter hover:text-fg"
      style={{ top: 'var(--space-xs)', right: 'var(--space-xs)', ...(copied ? { color: 'var(--ok)' } : null) }}
    >
      {copied ? <Check size={ICON.micro} strokeWidth={1.5} /> : <Copy size={ICON.micro} strokeWidth={1.5} />}
      <span className="sr-only">{copied ? 'copied' : ''}</span>
    </button>
  );
}

const MarkdownView = lazy(() => import('./MarkdownView'));

/** The scratchpad's own markdown component: the `narrow` variant is for
 *  surfaces that mount it directly rather than forking it. */
export function Markdown({ obj, narrow = false, boxed = true }: {
  obj: Component; narrow?: boolean;
  /** sit in a Card of its own (a pushed markdown); a panel body is already
   *  inside the panel's box and passes false — cards do not nest */
  boxed?: boolean;
}) {
  // the real renderer, lazy — see MarkdownView.tsx for why the stopgap went
  return (
    // doc-prose: the scratchpad's markdown is a long-form reading surface,
    // not chrome — same long-form scale as every other one.
    <Suspense fallback={<RenderSkeleton kind="markdown" />}>
      {boxed ? (
        <Card className="doc-prose pad-card">
          <div className="doc-measure"><MarkdownView text={String(obj.text ?? '')} narrow={narrow} reading /></div>
        </Card>
      ) : (
        <div className="doc-prose doc-measure"><MarkdownView text={String(obj.text ?? '')} narrow={narrow} reading /></div>
      )}
    </Suspense>
  );
}

function StatusView({ obj }: { obj: Component }) {
  const items = Array.isArray(obj.items) ? obj.items : [];
  if (!items.length) return <TextFallback obj={obj} />;
  return (
    <Card dense className="flex flex-col gap-2xs text-body">
      {items.map((it, i) => {
        const item = it as Record<string, unknown>;
        return (
          <div key={i} className="flex items-baseline justify-between gap-lg">
            <span className="text-fg-muted">{String(item.label ?? item.key ?? '')}</span>
            <span className="text-fg">{String(item.value ?? item.text ?? '')}</span>
          </div>
        );
      })}
    </Card>
  );
}

/** A deliberately small syntax pass — comments faint, strings in the
 *  speaking hue, keywords in the thinking hue — so code stops diverging
 *  from the (coloured) diff view without importing an editor. Language
 *  only picks the comment marker; the token classes are shared. */
const CODE_KEYWORDS = new Set([
  'def', 'class', 'import', 'from', 'return', 'if', 'else', 'elif', 'for',
  'while', 'try', 'except', 'finally', 'with', 'as', 'lambda', 'yield',
  'async', 'await', 'raise', 'pass', 'break', 'continue', 'in', 'not',
  'and', 'or', 'is', 'None', 'True', 'False', 'const', 'let', 'var',
  'function', 'interface', 'type', 'export', 'default', 'new', 'this',
  'null', 'undefined', 'true', 'false', 'fn', 'pub', 'struct', 'impl',
  'match', 'case', 'switch', 'void', 'static', 'public', 'private',
]);

export function highlightCode(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /(#[^\n]*|\/\/[^\n]*)|("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`)|\b([A-Za-z_][A-Za-z0-9_]*)\b/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let k = 0;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push(text.slice(last, m.index));
    if (m[1]) {
      out.push(<span key={k++} className="text-fg-faint">{m[1]}</span>);
    } else if (m[2]) {
      out.push(<span key={k++} style={{ color: 'var(--speaking)' }}>{m[2]}</span>);
    } else if (m[3] && CODE_KEYWORDS.has(m[3])) {
      out.push(<span key={k++} style={{ color: 'var(--thinking)' }}>{m[3]}</span>);
    } else {
      out.push(m[0]);
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

function CodeView({ obj }: { obj: Component }) {
  // `text` is the documented field (same as markdown/diagram/panel), but the
  // system prompt never spells that out for `code` specifically — a model
  // guessing a field named after the type itself is a plausible enough miss
  // that this falls back to `code` rather than rendering an empty body.
  const content = obj.text ?? obj.code;
  const text = String(content ?? '');
  return (
    <div className="rounded-md border border-line">
      {(obj.title || obj.language) ? (
        <div className={`pad-label px-md py-xs text-label uppercase ${ROW_RULE.below}`}>
          {String(obj.title || obj.language)}
        </div>
      ) : null}
      <div className="relative">
        <pre className="overflow-x-auto p-lg pr-3xl font-mono text-body text-fg">
          {highlightCode(text)}
        </pre>
        <CodeBlockCopyButton text={text} />
      </div>
    </div>
  );
}

class RenderErrorBoundary extends ReactComponent<
  { fallback: ReactNode; children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

/** The raw source of a component — what the conversation stub shows on
 *  expand and what the copy button copies (one rule, every kind): the
 *  text payload verbatim where one exists (markdown, mermaid, code),
 *  else the JSON object itself. */
export function rawSource(obj: Component): string {
  return typeof obj.text === 'string' && obj.text
    ? String(obj.text) : JSON.stringify(obj, null, 2);
}

export function ComponentRenderer({ obj, narrow = false, live = false }: {
  obj: Component;
  /** the component came from the live conversation: a `choice` becomes
   *  clickable and submits its answer as a typed turn */
  live?: boolean;
  /** phone-width pane: diagram and qr lose content rather than wrapping
   *  at that width (vori/components.py MOBILE_UNFIT, the 40-column
   *  audit) — they render their text form instead of cropping */
  narrow?: boolean;
}) {
  const inner = (() => {
    if (narrow && (obj.type === 'diagram' || obj.type === 'qr')) {
      return <TextFallback obj={obj} />;
    }
    switch (obj.type) {
      case 'code': return <CodeView obj={obj} />;
      case 'panel':
        return (
          <Card dense>
            {obj.title ? <div className="pad-label text-label">{String(obj.title)}</div> : null}
            <div className="mt-2xs">
              <Markdown obj={obj} narrow={narrow} boxed={false} />
            </div>
          </Card>
        );
      case 'table': return <TableView obj={obj} />;
      case 'list': {
        const items = (Array.isArray(obj.items) ? obj.items : [])
          .map((it, i) => <li key={i}><ListItem item={it} /></li>);
        const cls = 'flex flex-col gap-sm rounded-md border border-line p-lg pl-3xl text-body text-fg';
        return obj.numbered
          ? <ol className={`list-decimal ${cls}`}>{items}</ol>
          : <ul className={`list-disc ${cls}`}>{items}</ul>;
      }
      case 'diff': return <DiffView obj={obj} />;
      case 'diagram': return <Diagram obj={obj} />;
      case 'choice': return <Choice obj={obj} live={live} />;
      case 'permission':
        return (
          <Card dense style={{ boxShadow: 'inset 3px 0 var(--accent)' }}>
            <div className="pad-label text-label">permission</div>
            <div className="mt-2xs text-body text-fg">{String(obj.question ?? obj.text ?? '')}</div>
          </Card>
        );
      case 'status': return <StatusView obj={obj} />;
      case 'qr': return <QrView obj={obj} />;
      case 'link': return <LinkView obj={obj} />;
      case 'image': return <ImageView obj={obj} narrow={narrow} />;
      case 'markdown': return <Markdown obj={obj} narrow={narrow} />;
      // An extension surface: stored HTML and CSS, filled in Python, mounted
      // in a sandboxed iframe. The fallback it gets is this file's own —
      // the frame's load deadline and a throw inside the host component both
      // end at `TextFallback`, one mechanism rather than two, and the plain
      // form the push always carries is what either one prints.
      case 'surface':
        return (
          <Suspense fallback={<RenderSkeleton kind="surface" />}>
            <SurfaceFrame obj={obj} fallback={<TextFallback obj={obj} />} />
          </Suspense>
        );
      // A stored page: fetched by id into a script-free sandbox. Its plain
      // form is markdown, so that is what it falls back to.
      case 'page':
        return (
          <Suspense fallback={<RenderSkeleton kind="page" />}>
            {/* the same glass card a pushed markdown sits in; the fallback
                is unboxed because cards do not nest */}
            <Card className="doc-prose pad-card">
              {(() => {
                const pageId = typeof obj.page === 'string' ? obj.page : '';
                // a recorded explainer's controls: drawn only while the Mac's
                // player holds this page's recording, else the frame alone
                const document = (
                  <Player pageId={pageId} stage={
                    <PageFrame
                      obj={obj}
                      fallback={<Markdown obj={{ type: 'markdown', text: String(obj.text ?? '') }} narrow={narrow} boxed={false} />}
                    />}
                  />
                );
                // a recording with a scene cut is a video: one scene at a
                // time, timed to the voice; the document is its fallback
                return obj.scenes === true && pageId ? (
                  <VideoPage pageId={pageId} version={Number(obj.version) || 1}
                    title={typeof obj.title === 'string' ? obj.title : undefined} fallback={document} />
                ) : document;
              })()}
            </Card>
          </Suspense>
        );
      default: return <TextFallback obj={obj} />;
    }
  })();
  // The title used to sit in the panel chrome next to the type, and both
  // read as noise up there: a header competes with the content instead of
  // introducing it. It belongs one level down, with the thing it names.
  // Skipped where the render already carries its own — `markdown` prints
  // the heading in its own text, `code` shows title-or-filename above the
  // block, `panel` puts it inside its border — otherwise the same words appear
  // twice on one screen.
  const titled = obj.title && !OWNS_TITLE.has(String(obj.type)) ? (
    <div className="flex flex-col gap-sm">
      <div className="pad-label text-label">{String(obj.title)}</div>
      {inner}
    </div>
  ) : inner;
  return <div className="pad-doc"><RenderErrorBoundary fallback={<TextFallback obj={obj} />}>{titled}</RenderErrorBoundary></div>;
}

/** Renders that print their own title, and so must not be given a second. */
const OWNS_TITLE = new Set(['markdown', 'code', 'panel']);

/** components.parse ported: a strict JSON block whose `type` is in the
 *  closed vocabulary; anything else is plain text (vori/components.py). */
export function parseComponent(text: string): Component | null {
  const t = (text || '').trim();
  if (!(t.startsWith('{') && t.endsWith('}'))) return null;
  try {
    const obj = JSON.parse(t);
    const kinds = ['code', 'panel', 'table', 'list', 'diff', 'diagram', 'choice', 'permission', 'status', 'qr', 'markdown', 'link', 'image', 'page'];
    if (obj && typeof obj === 'object' && kinds.includes(obj.type)) return obj as Component;
  } catch {
    /* plain text */
  }
  return null;
}
