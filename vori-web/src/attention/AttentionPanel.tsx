/**
 * The attention panel: what is owed by the user, already ranked by the
 * server, one card per item. The card is
 * the action written as the action, with why it is owed, a small tag for its
 * goal and source, its age or due time, and buttons by kind:
 *
 *   approve / answer (live gates)  Approve, Deny · Open · Pause · details
 *   review, do                     Open (primary), Mark handled
 *   acknowledge                    Acknowledge
 *   every stored item              Snooze, Not needed
 *
 * A live gate (a permission ask, a blocked question, a failing trigger, a
 * service notice) has no Done, Snooze or Not needed: its exit is the gate
 * itself, and the server refuses those acts on it. Two or more items for the
 * same goal sit under one goal heading. Items with folded parts show them as
 * a checklist under the card.
 *
 * Built on the shared InfoPanel (infopanel/InfoPanel.tsx) as an overlay; the
 * bell is the toggle and owns Esc. The panel never auto-closes when empty.
 */

import { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { pendingAct } from '../components/pendingAction';
import { Button } from '../components/Button';
import { InfoPanel } from '../infopanel/InfoPanel';
import { useIsDesktop } from '../app/useBreakpoint';
import { onExternalLinkClick } from '../app/externalLinks';
import { useOverlay } from '../store/overlays';
import { PendingButton } from '../components/PendingButton';
import { CircleCheck, X } from 'lucide-react';
import { EmptyState } from '../components/EmptyState';
import { ICON } from '../components/icons';
import { useWired } from '../store/wired';
import { openingOf, useStage, useStageItems, type StageItem } from './stage';
import { useAttention } from '../store/slices';
import { waitingInVSCode } from './askOrigin';

/** Snooze hides an item for this long; it comes back by itself. */
export const SNOOZE_S = 3600;

function Elapsed({ since }: { since: number }) {
  const [, tick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, []);
  if (!since) return null;
  const s = Math.max(0, Math.floor(Date.now() / 1000 - since));
  const label = s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m`
    : s < 86400 ? `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
    : `${Math.floor(s / 86400)}d`;
  return <span className="font-mono text-body text-fg-faint">{label}</span>;
}

/** "due in 3h" / "overdue 2h" for an item that has a time. */
function dueLabel(due: number, nowS: number): string {
  const d = due - nowS;
  const abs = Math.abs(d);
  const span = abs < 3600 ? `${Math.max(1, Math.floor(abs / 60))}m`
    : abs < 86400 ? `${Math.floor(abs / 3600)}h` : `${Math.floor(abs / 86400)}d`;
  return d >= 0 ? `due in ${span}` : `overdue ${span}`;
}

/** The items under their goal heading when two or more share a goal; the
 *  rest stand alone. The server's order is kept: a group sits where its
 *  first item was. */
export interface Group { goal: string; items: StageItem[] }

export function groupByGoal(items: StageItem[]): Group[] {
  const counts = new Map<string, number>();
  for (const it of items) if (it.goalId) counts.set(it.goalId, (counts.get(it.goalId) ?? 0) + 1);
  const out: Group[] = [];
  const at = new Map<string, Group>();
  for (const it of items) {
    if (it.goalId && (counts.get(it.goalId) ?? 0) >= 2) {
      let g = at.get(it.goalId);
      if (!g) { g = { goal: it.goalId, items: [] }; at.set(it.goalId, g); out.push(g); }
      g.items.push(it);
    } else {
      out.push({ goal: '', items: [it] });
    }
  }
  return out;
}

function OpenButton({ it }: { it: StageItem }) {
  const navigate = useNavigate();
  const openTask = useOverlay((s) => s.openTask);
  const closePanel = useStage((s) => s.closePanel);
  const op = openingOf(it);
  if (op.to === 'none') return null;
  if (op.to === 'link') {
    return (
      <a href={op.url} target="_blank" rel="noopener noreferrer" onClick={onExternalLinkClick}
         className="text-body underline decoration-line underline-offset-2 hover:decoration-fg"
         style={{ color: 'var(--accent-text)' }}>
        Open
      </a>
    );
  }
  return (
    <Button variant="primary" size="compact"
            onClick={() => {
              if (op.to === 'task') { openTask(op.label); closePanel(true); }
              else navigate(op.path);
            }}>
      Open
    </Button>
  );
}

function ItemCard({ it }: { it: StageItem }) {
  const permWired = useWired({ acts: ['approve', 'deny'] });
  const alwaysWired = useWired({ acts: ['always'] });
  const pauseWired = useWired({ acts: ['trigger_pause'] });
  const itemWired = useWired({ acts: ['attention_resolve', 'attention_drop', 'attention_snooze'] });
  const ackWired = useWired({ acts: ['attention_acknowledge'] });
  const ask = it.ask;
  const inVSCode = !!ask && waitingInVSCode(ask);
  const edge = it.irreversible ? 'var(--error)' : it.kind === 'acknowledge' ? 'var(--line)' : 'var(--accent)';
  const nowS = Date.now() / 1000;
  const tag = [it.goalId, it.sourceKind].filter(Boolean).join(' · ');
  const stored = !it.live;
  const open = <OpenButton it={it} />;
  // Open is the primary whenever it exists; the closing acts sit quieter beside it
  const opens = openingOf(it).to !== 'none' && it.gate !== 'permission' && it.gate !== 'notice' && it.gate !== 'consent';

  return (
    <div data-item={it.id} data-kind={it.kind} data-notice={it.noticeId}
         data-glass-card
         className="rounded-sm border border-line bg-raised p-md"
         style={{ borderLeft: `2px solid ${edge}` }}>
      <div className="flex items-baseline gap-sm">
        <span className="min-w-0 text-body font-semibold text-fg [overflow-wrap:anywhere]">{it.text}</span>
        <span className="ml-auto flex shrink-0 items-baseline gap-sm">
          {it.due > 0 && <span className="font-mono text-body text-fg-faint">{dueLabel(it.due, nowS)}</span>}
          <Elapsed since={it.at} />
          {it.gate === 'notice' && (
            <PendingButton aria-label="close notice"
              onClick={() => pendingAct('notice_dismiss', { id: it.noticeId ?? '' })}
              className="vori-tap-min text-fg-faint transition hover:text-fg">
              <X size={ICON.inline} strokeWidth={1.5} />
            </PendingButton>
          )}
        </span>
      </div>
      {it.why && <div className="mt-2xs text-body text-fg-muted [overflow-wrap:anywhere]">{it.why}</div>}
      {tag && <div className="mt-2xs font-mono text-body text-fg-faint [overflow-wrap:anywhere]">{tag}</div>}
      {it.parts.length > 1 && (
        <ul className="mt-xs flex list-disc flex-col gap-2xs pl-lg text-body text-fg-muted">
          {it.parts.map((p, i) => <li key={`${p.source_id}:${p.at}:${i}`}>{p.action}</li>)}
        </ul>
      )}
      {ask && inVSCode && (
        <div className="mt-xs font-mono text-body text-fg-faint">waiting in VS Code</div>
      )}
      <div className="mt-md flex flex-wrap items-center gap-sm">
        {ask && !inVSCode && (
          <>
            <Button variant="primary" size="compact" disabled={!permWired.wired}
                    onClick={() => pendingAct('approve', {})}>Approve</Button>
            <Button variant="secondary" size="compact" disabled={!permWired.wired}
                    onClick={() => pendingAct('deny', {})}>Deny</Button>
            {ask.can_always && (
              <Button variant="ghost" size="compact" disabled={!alwaysWired.wired}
                      onClick={() => pendingAct('always', { scope: 'tool' })}>
                always allow {ask.tool_label || ask.tool}
              </Button>
            )}
          </>
        )}
        {it.gate === 'consent' && (
          <span className="font-mono text-body text-fg-faint">answer by voice, or type on Home</span>
        )}
        {it.gate === 'trigger' && (
          <Button variant="secondary" size="compact" disabled={!pauseWired.wired}
                  onClick={() => pendingAct('trigger_pause', { slug: it.triggerSlug ?? '' })}>
            Pause
          </Button>
        )}
        {it.gate === 'notice' && it.url && (
          <a href={it.url} target="_blank" rel="noopener noreferrer" onClick={onExternalLinkClick}
             className="text-body underline decoration-line underline-offset-2 hover:decoration-fg"
             style={{ color: 'var(--accent-text)' }}>
            details
          </a>
        )}
        {it.gate !== 'permission' && it.gate !== 'notice' && it.gate !== 'consent' && open}
        {stored && it.kind === 'acknowledge' && (
          <Button variant={opens ? 'secondary' : 'primary'} size="compact" disabled={!ackWired.wired}
                  onClick={() => pendingAct('attention_acknowledge', { id: it.id })}>
            Acknowledge
          </Button>
        )}
        {stored && it.kind !== 'acknowledge' && (
          <Button variant={opens ? 'ghost' : 'primary'} size="compact" disabled={!itemWired.wired}
                  onClick={() => pendingAct('attention_resolve', { id: it.id })}>
            Mark handled
          </Button>
        )}
        {stored && (
          <>
            <Button variant="ghost" size="compact" disabled={!itemWired.wired}
                    onClick={() => pendingAct('attention_snooze',
                      { id: it.id, until: Math.floor(Date.now() / 1000) + SNOOZE_S })}>
              Snooze
            </Button>
            <Button variant="ghost" size="compact" disabled={!itemWired.wired}
                    onClick={() => pendingAct('attention_drop', { id: it.id })}>
              Not needed
            </Button>
          </>
        )}
      </div>
    </div>
  );
}

const CLOSED_BY_WORD: Record<string, string> = {
  conversation: 'by Ginu', auto: 'seen done', janitor: 'by Ginu',
};

/** What Ginu closed for the user in the last 24 hours, with the note that
 *  says how it knew, so a close they did not make can be checked. Absent from
 *  an older backend, and empty most days: then it draws nothing. */
export function ClosedForYou() {
  const rows = useAttention((s) => s.data.closed_for_you);
  if (!Array.isArray(rows) || rows.length === 0) return null;
  return (
    <section aria-label="closed for you" data-closed-for-you className="mt-md flex flex-col gap-xs">
      <h3 className="font-mono text-label font-semibold uppercase text-fg-faint">closed for you · last 24h</h3>
      <ul className="flex flex-col gap-xs">
        {rows.map((r) => (
          <li key={r.id} data-closed={r.id} className="text-body text-fg-muted">
            <div>
              <span>{r.action}</span>{' '}
              <span className="font-mono text-fg-faint">
                {r.state} · {CLOSED_BY_WORD[r.closed_by] ?? r.closed_by} · <Elapsed since={r.closed_at} /> ago
              </span>
            </div>
            {r.closed_note && <div className="text-fg-faint">{r.closed_note}</div>}
          </li>
        ))}
      </ul>
    </section>
  );
}

// InfoPanel's own body region owns scrolling and padding, so this renders
// straight into it.
export function PanelBody() {
  const { items } = useStageItems();
  const groups = groupByGoal(items);
  return (
    <div className="flex min-h-full flex-col gap-sm">
      {items.length === 0 && (
        <EmptyState
          plain
          role="status"
          icon={<CircleCheck size={ICON.nav} strokeWidth={1.5} aria-hidden="true" />}
          heading="Nothing needs you right now"
          description="Approvals, questions and reviews will appear here."
        />
      )}
      {groups.map((g) => g.goal ? (
        <section key={`goal:${g.goal}`} aria-label={g.goal} className="flex flex-col gap-sm">
          <h3 className="font-mono text-label font-semibold uppercase text-fg-faint">{g.goal}</h3>
          {g.items.map((it) => <ItemCard key={it.id} it={it} />)}
        </section>
      ) : (
        <ItemCard key={g.items[0].id} it={g.items[0]} />
      ))}
      <ClosedForYou />
    </div>
  );
}

/** The one instance. Desktop: a right-edge overlay. Phone (mobile nav v2 C5):
 *  no overlay at all — the panel is the `/attention` page (AttentionScreen).
 *  Every existing opener keeps working untouched: they all set `panelOpen`,
 *  and on a phone that is turned straight into the navigation. Chosen by
 *  width, never drawn and hidden. */
export function AttentionPanel() {
  const isDesktop = useIsDesktop();
  return isDesktop ? <AttentionOverlay /> : <AttentionRedirect />;
}

function AttentionRedirect() {
  const panelOpen = useStage((s) => s.panelOpen);
  const close = useStage((s) => s.closePanel);
  const navigate = useNavigate();
  const { pathname } = useLocation();
  useEffect(() => {
    if (!panelOpen) return;
    close(false);
    if (pathname !== '/attention') navigate('/attention');
  }, [panelOpen, close, navigate, pathname]);
  return null;
}

/** A right-edge overlay. `ignoreCloseSelector` keeps a click on the bell from
 *  closing the panel via click-out and then reopening it via the bell's own
 *  onClick in the same gesture. */
function AttentionOverlay() {
  const panelOpen = useStage((s) => s.panelOpen);
  const animate = useStage((s) => s.animate);
  const close = useStage((s) => s.closePanel);

  return (
    <InfoPanel
      open={panelOpen}
      onClose={() => close(true)}
      animate={animate}
      title="Attention"
      closeOnEscape={false}
      ignoreCloseSelector="[data-attention-bell]"
      mobileVariant="dropdown"
    >
      <PanelBody />
    </InfoPanel>
  );
}
