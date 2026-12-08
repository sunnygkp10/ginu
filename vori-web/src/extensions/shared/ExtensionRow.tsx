import { Presence } from '../../components/Presence';
/**
 * One row in any Extensions list (extshell brief) — every area's list
 * screen reuses this exact row rather than drawing its own. Name at
 * `text-subhead`, the use-when truncated to a single line at `text-body`,
 * a chip row at `text-label` (product chips plus a `badges` slot for
 * whatever's kind-specific — a "found in `<repo>`" word for Skills, a
 * tool count for Integrations), and a right-aligned state cluster.
 *
 * The state cluster's three signals are composed the same way
 * `StatusMark` (StatusPill.tsx) and `StateGlyph` build theirs — a small
 * glyph wrapped in the app's one `Tooltip`, colour carrying the meaning,
 * shape carrying it a second time for colour-blind readers — rather than
 * literally reusing `StateGlyph`'s fixed `running|blocked|unseen|failed`
 * union, which has no state for "modified" or "update available".
 */
import { ArrowUpCircle, Lock, Pause } from 'lucide-react';
import type { ReactNode } from 'react';
import { Tooltip } from '../../components/Tooltip';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons'
import { ROW_RULE } from '../../components/Divider';

function ModifiedDot() {
  return (
    <Tooltip content="modified — edited since it was installed">
      <span
        aria-label="modified"
        className="inline-block h-1.5 w-1.5 shrink-0 rounded-pill"
        style={{ background: 'var(--fg-muted)' }}
      />
    </Tooltip>
  );
}

function UpdateBadge() {
  return (
    <Tooltip content="an update is available from its source">
      <Tag tone="status" color="listening" className="gap-2xs">
        <ArrowUpCircle size={ICON.micro} strokeWidth={1.5} />
        update
      </Tag>
    </Tooltip>
  );
}

function LockedOrPausedGlyph({ locked, paused }: { locked: boolean; paused: boolean }) {
  if (locked) {
    // the word, not a bare glyph: nobody should have to hover to learn it
    return (
      <Tooltip content="Ginu's own — locked to name, spoken form and body additions only">
        <span className="inline-flex w-20 shrink-0 items-center justify-end gap-2xs text-body text-fg-faint">
          <Lock size={ICON.micro} strokeWidth={1.5} aria-label="locked" role="img" />
          Built in
        </span>
      </Tooltip>
    );
  }
  if (paused) {
    return (
      <Tooltip content="paused — disabled">
        <Pause size={ICON.micro} strokeWidth={1.5} aria-label="paused" role="img" className="shrink-0 text-fg-faint" />
      </Tooltip>
    );
  }
  return null;
}

export function ExtensionRow({
  name, useWhen, products = [], badges, modified = null, updateAvailable = false,
  locked = false, enabled = true, stateInWords = false, onClick, leftEdge = false, errorBadge, rowExtra,
}: {
  name: string;
  useWhen: string;
  products?: string[];
  /** kind-specific badges — a tool count, "found in <repo>", etc. */
  badges?: ReactNode;
  /** `null` = nothing to compare against (no source); never render as false */
  modified?: boolean | null;
  updateAvailable?: boolean;
  /** a system item — shows a lock glyph instead of the pause glyph, and
   *  never renders as paused even if `enabled` is false */
  locked?: boolean;
  enabled?: boolean;
  /** the caller already states paused/running in words in `badges` — so
   *  the bare pause glyph is not drawn a second time */
  stateInWords?: boolean;
  onClick?: () => void;
  /** a red left edge — Triggers' consecutive-error state (task 40) */
  leftEdge?: boolean;
  /** a chip in the top-right cluster beside modified/update/locked — e.g.
   *  Triggers' `error` chip; kept out of the fixed four-signal union
   *  above (see the module comment) rather than growing it a fifth time */
  errorBadge?: ReactNode;
  /** a control that must be its own interactive element, never nested
   *  inside the row's own button — Triggers' row-level pause (task 40).
   *  Rendered as a sibling of the clickable region, not inside it. */
  rowExtra?: ReactNode;
}) {
  const clickableClass = 'min-w-0 flex-1 flex-col gap-2xs py-sm text-left transition';
  const inner = (
    <>
      <div className="flex items-center gap-sm">
        <span className="min-w-0 flex-1 truncate text-subhead text-fg">{name}</span>
        <span className="flex shrink-0 items-center gap-sm">
          {modified === true && <ModifiedDot />}
          {updateAvailable && <UpdateBadge />}
          {errorBadge}
          <LockedOrPausedGlyph locked={locked} paused={!locked && !enabled && !stateInWords} />
        </span>
      </div>
      <p className="truncate text-body text-fg-muted">{useWhen}</p>
      <Presence>{(products.length > 0 || badges) && (
        <div className="flex flex-wrap items-center gap-xs">
          {products.map((p) => (
            <Tag key={p}>{p}</Tag>
          ))}
          {badges}
        </div>
      )}</Presence>
    </>
  );
  const clickable = onClick
    ? <button type="button" onClick={onClick} className={`flex ${clickableClass}`}>{inner}</button>
    : <div className={`flex ${clickableClass}`}>{inner}</div>;
  return (
    <div
      className={`flex w-full items-center gap-sm ${ROW_RULE.below} transition last:after:hidden hover:bg-hover ${leftEdge ? 'pl-sm' : ''}`}
      style={leftEdge ? { borderLeft: '2px solid var(--error)' } : undefined}
    >
      {clickable}
      {rowExtra}
    </div>
  );
}
