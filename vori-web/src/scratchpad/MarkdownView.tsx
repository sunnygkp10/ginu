/**
 * Markdown on the scratchpad, rendered by the standard renderer with the
 * tables extension — lazy-loaded like Mermaid and Monaco, so the initial
 * bundle carries none of it.
 *
 * This replaces a four-rule stopgap (paragraphs, headings, fences, bullets)
 * that silently printed everything else as literal text: a `| table |`
 * arrived as pipes, `**bold**` as asterisks, and a brief written for a
 * human read as a brief written for a parser. Every element below is mapped
 * onto the theme tokens by hand — the renderer supplies structure and
 * nothing else, so the result reads as vori in all four themes.
 * This is the app's ONE prose renderer: the scratchpad dispatches to it
 * and the info panel bodies every ⓘ with it (the About screen's own pages
 * were a third caller until About was stripped).
 * So it does not get a "panel mode" and a "long-form mode" — it maps each
 * markdown element onto the type role that element IS, and a heading is
 * then the same size in a 340px flyout as it is on a full-width page
 * (frontend-arch §5.5).
 *
 * The old note here said headings had to stay flattened because the only
 * step above body was 20px and read as a foreign document dropped beside a
 * panel. That was a symptom of a ramp with a hole in it, not a rule: the
 * scale now has subhead and heading between body and title, so hierarchy
 * can be size again rather than weight standing in for it.
 *
 * A fenced code block is not always code. A ```mermaid fence gets the same
 * Mermaid engine the standalone `diagram` component uses (Mermaid.tsx) —
 * one renderer, never a fork of it, so a diagram inside a markdown push
 * looks and fails exactly like a pushed `diagram` does, full-screen door
 * included. Any other fence gets the same small highlighter the `code`
 * component uses (renderers.tsx's `highlightCode`). Both are read off the
 * fence's own info string (mdast already gives every fenced block, ``` or
 * ~~~, a `language-xxx` class on its `code` node — nothing here needs to
 * re-parse the fence itself), so a fence inside a list or a blockquote gets
 * the same treatment as one at the top level.
 */

import { isValidElement, lazy, Suspense, useMemo } from 'react';
import { Skeleton } from '../components/SurfaceSkeleton';
import type { ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import type { Components } from 'react-markdown';
import { CodeBlockCopyButton, highlightCode } from './renderers';
import { onExternalLinkClick } from '../app/externalLinks';
import { ROW_RULE } from '../components/Divider';

const Mermaid = lazy(() => import('./Mermaid'));

// The same pulse Mermaid.tsx itself shows while `mermaid.render` is still
// working — reused here for the moment before that chunk has even arrived.
const DIAGRAM_SKELETON = (
  <Skeleton className="h-32" />
);

/** `pre`'s child is the AST's `code` node, not yet rendered — its own
 *  `className`/`children` props are still readable off the element
 *  descriptor, which is how the language and the raw text get out without
 *  re-parsing the fence. */
function fenceInfo(node: ReactNode): { lang: string | null; text: string } | null {
  if (!isValidElement(node)) return null;
  const props = node.props as { className?: string; children?: ReactNode };
  const lang = /language-(\S+)/.exec(props.className ?? '')?.[1]?.toLowerCase() ?? null;
  return { lang, text: String(props.children ?? '').replace(/\n$/, '') };
}

function CodeFence({ lang, text, narrow }: {
  lang: string | null; text: string; narrow: boolean;
}) {
  // Unfit on a phone-width pane exactly like the `diagram` component
  // (mobile-component-fit.md) — the source is still legible as a fence,
  // rendering it as one costs nothing extra here.
  if (lang === 'mermaid' && !narrow) {
    return (
      <div className="doc-wide">
        <Suspense fallback={DIAGRAM_SKELETON}>
          <Mermaid source={text} />
        </Suspense>
      </div>
    );
  }
  // a fence in a document wears its language as a kicker over the code, in the
  // document label colour; the copy button stays pinned to the corner
  return (
    <div className="doc-wide doc-fence relative overflow-hidden rounded-md border border-edge">
      {lang ? <div className="doc-fence-head doc-kicker px-md py-xs pr-3xl text-label uppercase">{lang}</div> : null}
      <pre className="overflow-x-auto bg-raised p-md pr-3xl font-mono text-body text-fg-muted">
        {highlightCode(text)}
      </pre>
      <CodeBlockCopyButton text={text} />
    </div>
  );
}

// `dense` shifts the whole ladder down one step from the default, the
// mirror of `bump`: the onboarding gate puts the full user agreement and
// privacy notice, back to back, on one scrollable screen, and needs their
// body copy at `text-label` — still a named role, never a literal size —
// to keep two long documents from forcing the gate itself to scroll for
// paragraphs before a reader ever reaches Accept.
//
// `reading` is the long-document variant (the scratchpad's markdown, panel
// and review docs): body copy takes the full ink rather than the muted one
// that suits a short note beside other chrome, and a table is set in the
// body face — monospace stays with code and diffs, the only things in a
// document that are code.
function buildComponents(narrow: boolean, bump = false, dense = false, inherit = false, reading = false): Components {
  // `inherit`: the text takes its colour from whatever wraps it (the user's
  // own bubble), so the roles and structure stay the assistant's but the
  // hue stays the bubble's.
  const muted = inherit ? '' : reading ? 'text-fg' : 'text-fg-muted';
  const fg = inherit ? '' : 'text-fg';
  const body = dense ? 'text-label' : bump ? 'text-subhead' : 'text-body';
  // a table header in a document is a kicker; elsewhere it is body-sized
  const thRole = reading ? 'doc-kicker text-label uppercase' : body;
  // `bump` is the info panel, whose own title is `text-heading`: a heading in
  // its body steps down to the body's role, so it can never out-shout the title
  // `reading` tops out at text-heading: a document inside a page is never
  // louder than the page's own section headings (display is for the hero).
  const h1 = dense ? 'text-heading' : reading ? 'text-heading' : bump ? body : 'text-title';
  const h2 = dense ? 'text-subhead' : reading ? 'text-subhead' : bump ? body : 'text-heading';
  const h3 = dense ? 'text-body' : reading ? 'text-body' : bump ? body : 'text-subhead';
  // the info panel's first paragraph is its "what is this" line (and the tour's
  // spoken lead): full ink, so it reads ahead of the muted bullets under it
  const lead = bump && !inherit ? '[.doc-blocks>&:first-child]:text-fg' : '';
  // info-panel bullets are one thought each; a breath between them keeps a
  // wrapped bullet from running into the next
  const listGap = bump ? 'gap-sm' : 'gap-2xs';

  return {
    h1: ({ children }) => <div data-h="1" className={`mt-2xs ${h1} font-semibold ${fg}`}>{children}</div>,
    // a section break: a hairline and two steps of space above h2, and space
    // above h3, on the spacing scale. None when it opens the document, and no
    // second rule when an h3 follows an h2 straight away. Reading only — the
    // info panel's 340px flyout keeps its own rhythm.
    h2: ({ children }) => (
      <div data-h="2" className={`${reading ? `mt-2xl ${ROW_RULE.above} pt-lg first:mt-0 first:before:hidden first:pt-0 ` : 'mt-2xs '}${h2} font-semibold ${fg}`}>{children}</div>
    ),
    h3: ({ children }) => (
      <div data-h="3" className={`${reading ? `mt-lg ${ROW_RULE.above} pt-md first:mt-0 first:before:hidden first:pt-0 [[data-h='2']+&]:mt-0 [[data-h='2']+&]:before:hidden [[data-h='2']+&]:pt-0 ` : ''}${h3} font-semibold ${fg}`}>{children}</div>
    ),
    // a heading is language, so it is never mono and never a faint shrunken
    // caps line under the body text: same role as body, weight carries it
    h4: ({ children }) => <div data-h="4" className={`${body} font-semibold ${fg}`}>{children}</div>,
    p: ({ children }) => <p className={`${body} ${muted} ${lead}`}>{children}</p>,
    strong: ({ children }) => <strong className={`font-semibold ${fg}`}>{children}</strong>,
    em: ({ children }) => <em className="italic">{children}</em>,
    a: ({ href, children }) => (
      <a href={href} target="_blank" rel="noreferrer" onClick={onExternalLinkClick} className="underline decoration-line underline-offset-2 hover:decoration-fg" style={reading ? undefined : { color: 'var(--listening)' }}>
        {children}
      </a>
    ),
    ul: ({ children }) => <ul className={`flex list-disc flex-col ${listGap} pl-xl ${body} ${muted}`}>{children}</ul>,
    ol: ({ children }) => <ol className={`flex list-decimal flex-col ${listGap} pl-xl ${body} ${muted}`}>{children}</ol>,
    li: ({ children }) => <li className="[&>p]:inline">{children}</li>,
    blockquote: ({ children }) => (
      <blockquote className={`border-l-2 border-line pl-md ${muted}`}>{children}</blockquote>
    ),
    hr: () => <hr className="border-line" />,
    // inline code vs a fenced block: react-markdown hands both to `code`,
    // and a fence arrives wrapped in `pre` — so `pre` owns the block (and
    // decides mermaid vs highlighted code vs plain), `code` only styles
    // itself when it is NOT inside one.
    pre: ({ children }) => {
      const info = fenceInfo(children);
      if (!info) {
        return (
          <pre className={`overflow-x-auto rounded-md bg-raised p-md font-mono ${body} ${muted} [&>code]:bg-transparent [&>code]:p-0`}>
            {children}
          </pre>
        );
      }
      return <CodeFence lang={info.lang} text={info.text} narrow={narrow} />;
    },
    // inline code is the one mono thing in a sentence: a hairline on the
    // sunken fill, so it shows on the light pad too, where the ground IS
    // raised. In a document it sits one role under the body, because Plex
    // Mono at body size has a larger x-height than the prose around it.
    code: ({ children }) => (
      <code className={`rounded-sm border border-edge bg-sunken px-2xs py-3xs font-mono ${reading ? 'text-label tracking-normal' : body} ${fg}`}>{children}</code>
    ),
    // the same grammar as the `table` component (TableView): body-face
    // cells, a semibold header over a rule, hairline rows — mono is for the
    // code inside a cell, never the cell. `doc-wide`: a comparison table
    // uses the whole pane while the prose around it keeps its line length.
    table: ({ children }) => (
      <div className="doc-wide doc-table max-w-full overflow-x-auto rounded-md border border-edge">
        <table className={`w-full border-collapse ${body}`}>{children}</table>
      </div>
    ),
    thead: ({ children }) => <thead>{children}</thead>,
    th: ({ children }) => (
      <th className={`min-w-[18ch] border-b border-line px-md py-sm text-left align-bottom ${thRole} font-semibold ${fg}`}>{children}</th>
    ),
    td: ({ children }) => (
      <td className={`min-w-[18ch] border-b border-line px-md py-sm align-top leading-normal ${muted} [&_code]:border-0 [&_code]:bg-transparent [&_code]:p-0 [&_code]:text-fg [&_code]:[overflow-wrap:anywhere]`}>{children}</td>
    ),
    // the LAST ROW has no rule under it. `last:[&>td]` would compile to
    // td:last-child, i.e. the last CELL of every row — which is what left the
    // right-hand column without row lines.
    tr: ({ children }) => <tr className="[&:last-child>td]:border-b-0">{children}</tr>,
  };
}

export default function MarkdownView({ text, narrow = false, bump = false, dense = false, inherit = false, reading = false }: {
  text: string; narrow?: boolean; bump?: boolean; dense?: boolean; inherit?: boolean;
  /** a long document, read start to finish: see buildComponents */
  reading?: boolean;
}) {
  const components = useMemo(
    () => buildComponents(narrow, bump, dense, inherit, reading),
    [narrow, bump, dense, inherit, reading],
  );
  return (
    <div className={`doc-blocks flex flex-col ${reading ? 'gap-lg' : 'gap-md'}`}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>{text}</ReactMarkdown>
    </div>
  );
}
