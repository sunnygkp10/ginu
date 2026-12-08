/**
 * The Surfaces detail screen's read-only, syntax-highlighted source view
 * (task 24 `surfaceui`, decision 12: "looking is allowed, hand-authoring
 * is not"). No Monaco, no textarea, no `contentEditable` — not here, not
 * anywhere on this screen. Tokens render as plain React text nodes
 * (`highlight.ts`), never `dangerouslySetInnerHTML`, so a surface's own
 * markup — however hostile — is always inert text here, never live HTML
 * in the surrounding app page (the sandboxed iframe is what may render it;
 * this view only ever displays it).
 */
import type { Token } from './highlight';
import { tokenizeCss, tokenizeHtml } from './highlight';

const TOKEN_COLOR: Record<NonNullable<Token['cls']>, string> = {
  tag: 'var(--accent-text)',
  attr: 'var(--fg-muted)',
  string: 'var(--ok)',
  comment: 'var(--fg-faint)',
  expr: 'var(--listening)',
  prop: 'var(--accent-text)',
  token: 'var(--listening)',
  punct: 'var(--fg-faint)',
};

function Highlighted({ tokens }: { tokens: Token[] }) {
  return (
    <>
      {tokens.map((t, i) => (t.cls
        ? <span key={i} style={{ color: TOKEN_COLOR[t.cls] }}>{t.text}</span>
        : <span key={i}>{t.text}</span>))}
    </>
  );
}

const BLOCK =
  'overflow-x-auto whitespace-pre-wrap break-words rounded-sm border border-line bg-sunken p-md font-mono text-body text-fg';

export function SourceView({ template, styles }: { template: string; styles: string }) {
  return (
    <div className="flex flex-col gap-md">
      <div>
        <div className="mb-2xs font-mono text-label uppercase text-fg-faint">template</div>
        <pre className={BLOCK}>
          <code>
            {template.trim()
              ? <Highlighted tokens={tokenizeHtml(template)} />
              : <span className="text-fg-faint">(empty)</span>}
          </code>
        </pre>
      </div>
      {styles.trim() && (
        <div>
          <div className="mb-2xs font-mono text-label uppercase text-fg-faint">styles</div>
          <pre className={BLOCK}>
            <code><Highlighted tokens={tokenizeCss(styles)} /></code>
          </pre>
        </div>
      )}
    </div>
  );
}
