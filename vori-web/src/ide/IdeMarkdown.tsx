/**
 * A reply, rendered as markdown for the VS Code panel: headings, lists,
 * emphasis, inline code, fenced code, tables and links.
 *
 * Safe by construction. react-markdown builds React elements from the parse
 * tree and has no raw-HTML path unless a plugin is added (none is): `<img
 * onerror=…>` in a reply shows as text. Links are held to http, https and
 * mailto, and are never followed by the frame — a click goes to the host,
 * which opens it with VS Code's own `openExternal`. Images are not fetched:
 * a reply cannot make this page load a remote URL.
 *
 * Inline code stays the confirmed-path question it always was (`Code`).
 */

import { isValidElement } from 'react';
import type { ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import type { Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { getHost, type ConfirmedPath } from '../app/host';
import { pathCandidate } from './links';

/** The only links a reply may carry. Everything else renders as plain text. */
export function safeHref(url: string | undefined): string | null {
  if (!url || /[\s\u0000-\u001f]/.test(url)) return null;
  try {
    const u = new URL(url);
    if (u.protocol === 'mailto:') return u.pathname ? url : null;
    return (u.protocol === 'http:' || u.protocol === 'https:') && u.hostname ? url : null;
  } catch {
    return null;
  }
}

function PathLink({ path, line, children }: { path: string; line: number | null; children: ReactNode }) {
  return (
    <button
      type="button"
      onClick={() => getHost().openPath(path, line)}
      className="cursor-pointer text-accent-text underline decoration-dotted underline-offset-2 transition hover:decoration-solid"
    >
      {children}
    </button>
  );
}

function InlineCode({ code, confirmed }: { code: string; confirmed: Map<string, ConfirmedPath> }) {
  const cand = pathCandidate(code);
  const hit = cand ? confirmed.get(cand.path) : undefined;
  const el = <code className="rounded-sm bg-raised px-2xs font-mono text-body">{code}</code>;
  if (!cand || !hit) return el;
  return <PathLink path={hit.abs} line={cand.line}>{el}</PathLink>;
}

function textOf(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (isValidElement(node)) return textOf((node.props as { children?: ReactNode }).children);
  return '';
}

function build(confirmed: Map<string, ConfirmedPath>): Components {
  return {
    h1: ({ children }) => <div className="mt-2xs text-heading font-semibold text-fg">{children}</div>,
    h2: ({ children }) => <div className="mt-2xs text-subhead font-semibold text-fg">{children}</div>,
    h3: ({ children }) => <div className="text-body font-semibold text-fg">{children}</div>,
    h4: ({ children }) => <div className="text-body font-semibold text-fg-muted">{children}</div>,
    h5: ({ children }) => <div className="text-body font-semibold text-fg-muted">{children}</div>,
    h6: ({ children }) => <div className="text-body font-semibold text-fg-muted">{children}</div>,
    p: ({ children }) => <p className="text-body text-fg">{children}</p>,
    strong: ({ children }) => <strong className="font-semibold">{children}</strong>,
    em: ({ children }) => <em className="italic">{children}</em>,
    del: ({ children }) => <del className="text-fg-muted">{children}</del>,
    a: ({ href, children }) => {
      const url = safeHref(href);
      if (!url) return <span>{children}</span>;
      return (
        <a
          href={url}
          title={url}
          rel="noreferrer noopener"
          onClick={(e) => { e.preventDefault(); getHost().openExternal(url); }}
          className="cursor-pointer text-accent-text underline underline-offset-2 hover:decoration-2"
        >
          {children}
        </a>
      );
    },
    // No remote fetch from a reply: the alt text stands in.
    img: ({ alt }) => <span className="text-fg-muted">{alt ? `[image: ${alt}]` : '[image]'}</span>,
    ul: ({ children }) => <ul className="flex list-disc flex-col gap-2xs pl-xl text-body text-fg">{children}</ul>,
    ol: ({ children }) => <ol className="flex list-decimal flex-col gap-2xs pl-xl text-body text-fg">{children}</ol>,
    li: ({ children }) => <li className="[&>p]:inline">{children}</li>,
    blockquote: ({ children }) => (
      <blockquote className="border-l-2 border-control-edge pl-md text-fg-muted">{children}</blockquote>
    ),
    hr: () => <hr className="border-line" />,
    pre: ({ children }) => (
      <pre className="overflow-x-auto rounded-md bg-raised p-md font-mono text-body text-fg" data-kind="fence">
        {textOf(children).replace(/\n$/, '')}
      </pre>
    ),
    // `pre` owns a fence (it prints the raw text above), so this is inline.
    code: ({ children }) => <InlineCode code={textOf(children)} confirmed={confirmed} />,
    table: ({ children }) => (
      <div className="overflow-x-auto rounded-md border border-line">
        <table className="w-full border-collapse text-body">{children}</table>
      </div>
    ),
    thead: ({ children }) => <thead className="bg-raised">{children}</thead>,
    th: ({ children }) => <th className="border-b border-line px-md py-xs text-left font-semibold">{children}</th>,
    td: ({ children }) => <td className="border-b border-line px-md py-xs align-top">{children}</td>,
    tr: ({ children }) => <tr className="last:[&>td]:border-b-0">{children}</tr>,
  };
}

export function IdeMarkdown({ text, confirmed }: { text: string; confirmed: Map<string, ConfirmedPath> }) {
  return (
    <div className="flex flex-col gap-sm break-words">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={build(confirmed)}
        // The renderer's own filter plus ours: a link that isn't http, https
        // or mailto loses its href (and with it, its anchor, above).
        urlTransform={(url) => safeHref(url) ?? ''}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
