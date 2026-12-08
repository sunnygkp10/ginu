/**
 * A minimal, dependency-free tokenizer for the Surfaces detail screen's
 * read-only source view (decision 12: looking is allowed, hand-authoring
 * is not — no Monaco, no textarea, so no syntax-highlighting library
 * either; this repo already carries `monaco-editor` for a real editor
 * elsewhere, `editor/MonacoPane.tsx`, which is exactly what this screen
 * must never become).
 *
 * Deliberately shallow: good enough to make a surface's own tags,
 * attributes, `{{ }}`/`{% %}` placeholders and `var(--token)` references
 * readable at a glance, not a real HTML/CSS parser. Output is plain
 * `{text, cls?}` tokens rendered as React text nodes (SourceView.tsx) —
 * never `dangerouslySetInnerHTML` — so a surface's own markup, however
 * hostile, is always inert text on this screen, the same guarantee the
 * sandboxed iframe gives the rendered half.
 */

export interface Token {
  text: string;
  cls?: 'tag' | 'attr' | 'string' | 'comment' | 'expr' | 'prop' | 'token' | 'punct';
}

const HTML_RE =
  /(<!--[\s\S]*?-->)|(\{\{[\s\S]*?\}\}|\{%[\s\S]*?%\})|(<\/?[a-zA-Z][\w:-]*)|([\w:-]+)(=)("[^"]*"|'[^']*')|(\/?>)/g;

export function tokenizeHtml(src: string): Token[] {
  const out: Token[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  HTML_RE.lastIndex = 0;
  // eslint-disable-next-line no-cond-assign
  while ((m = HTML_RE.exec(src))) {
    if (m.index > last) out.push({ text: src.slice(last, m.index) });
    if (m[1]) out.push({ text: m[1], cls: 'comment' });
    else if (m[2]) out.push({ text: m[2], cls: 'expr' });
    else if (m[3]) out.push({ text: m[3], cls: 'tag' });
    else if (m[4] && m[5] && m[6]) {
      out.push({ text: m[4], cls: 'attr' });
      out.push({ text: m[5] });
      out.push({ text: m[6], cls: 'string' });
    } else if (m[7]) out.push({ text: m[7], cls: 'tag' });
    last = HTML_RE.lastIndex;
  }
  if (last < src.length) out.push({ text: src.slice(last) });
  return out;
}

const CSS_RE = /(\/\*[\s\S]*?\*\/)|(var\(--[\w-]+\))|([{};:])|([a-zA-Z-]+)(?=\s*:)/g;

export function tokenizeCss(src: string): Token[] {
  const out: Token[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  CSS_RE.lastIndex = 0;
  // eslint-disable-next-line no-cond-assign
  while ((m = CSS_RE.exec(src))) {
    if (m.index > last) out.push({ text: src.slice(last, m.index) });
    if (m[1]) out.push({ text: m[1], cls: 'comment' });
    else if (m[2]) out.push({ text: m[2], cls: 'token' });
    else if (m[3]) out.push({ text: m[3], cls: 'punct' });
    else if (m[4]) out.push({ text: m[4], cls: 'prop' });
    last = CSS_RE.lastIndex;
  }
  if (last < src.length) out.push({ text: src.slice(last) });
  return out;
}
