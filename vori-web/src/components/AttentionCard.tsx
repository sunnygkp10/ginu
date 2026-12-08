import { PendingButton } from './PendingButton';
import { pendingAct } from './pendingAction';
/**
 * AttentionCard: the one place accent is allowed — accent means needs-you,
 * nowhere else. Two shapes: a pending permission (approve / deny /
 * always) and an attention-queue item (question / choice / report).
 */

import { CircleHelp, TriangleAlert } from 'lucide-react';
import { useEffect, useState } from 'react';
import type { AttentionItem, PermissionAsk } from 'vori-types';
import { Button } from './Button';
import { CloseButton } from './CloseButton';
import { useWired } from '../store/wired';
import { askFrom, waitingInVSCode } from '../attention/askOrigin';
import { ICON } from './icons'

function Elapsed({ since }: { since: number }) {
  const [, tick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, []);
  if (!since) return null;
  const s = Math.max(0, Math.floor(Date.now() / 1000 - since));
  const label = s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m` : `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
  return <span className="font-mono text-body text-fg-faint">{label}</span>;
}

export function PermissionCard({ ask }: { ask: PermissionAsk }) {
  const wired = useWired({ acts: ['approve', 'deny'] });
  const alwaysWired = useWired({ acts: ['always'] });
  const dismissWired = useWired({ acts: ['permission_dismiss'] });
  const inVSCode = waitingInVSCode(ask);
  const command =
    typeof ask.tool_input === 'object' && ask.tool_input !== null
      ? String((ask.tool_input as Record<string, unknown>).command ?? '')
      : '';

  return (
    <div data-glass-card className="min-w-0 break-words rounded-md border bg-raised p-lg" style={{ borderColor: 'var(--accent)' }}>
      <div className="flex items-center gap-sm">
        {ask.irreversible
          ? <TriangleAlert size={ICON.control} style={{ color: 'var(--accent)' }} />
          : <CircleHelp size={ICON.control} style={{ color: 'var(--accent)' }} />}
        <span className="font-mono text-label uppercase" style={{ color: 'var(--accent-text)' }}>
          Attention
        </span>
        <span className="text-body text-fg-muted">from: {askFrom(ask)}</span>
        <span className="ml-auto"><Elapsed since={ask.asked_at} /></span>
        {/* close, not "no": hides the card and answers nothing — the ask stays
            parked and the card can be brought back from Home */}
        <CloseButton
          ariaLabel="dismiss without answering"
          size={ICON.inline}
          disabled={!dismissWired.wired}
          onClose={() => { void pendingAct('permission_dismiss', { request_id: ask.request_id, agent: ask.agent }); }}
        />
      </div>
      <div className="mt-sm text-body text-fg">
        asks to{' '}
        <span className="font-medium">
          {typeof ask.obj === 'string' && ask.obj
            ? ask.obj
            : String((ask.obj as Record<string, unknown>)?.summary ?? ask.action_class)}
        </span>
        {ask.irreversible && (
          <span className="ml-sm text-body" style={{ color: 'var(--accent-text)' }}>
            cannot be undone
          </span>
        )}
      </div>
      {ask.why_line && (
        <div className="mt-2xs text-body text-fg-faint">{ask.why_line}</div>
      )}
      {command && (
        <pre className="mt-sm whitespace-pre-wrap break-words rounded-sm bg-sunken px-md py-sm font-mono text-body text-fg-muted md:overflow-x-auto md:whitespace-pre">
          $ {command}
        </pre>
      )}
      {inVSCode ? (
        <div className="mt-md font-mono text-body text-fg-faint">waiting in VS Code</div>
      ) : (
      <div className="mt-md flex items-center gap-sm">
        <Button variant="primary" disabled={!wired.wired} onClick={() => pendingAct('approve', {})}>
          Approve
        </Button>
        <Button variant="secondary" disabled={!wired.wired} onClick={() => pendingAct('deny', {})}>
          Deny
        </Button>
        {/* never on the serious list: those always ask (permission modes §5.2) */}
        {ask.can_always && ask.why !== 'serious' && (
          <PendingButton
            disabled={!alwaysWired.wired}
            onClick={() => pendingAct('always', { scope: 'tool' })}
            className="rounded-sm px-md py-xs text-body text-fg-faint transition hover:text-fg-muted disabled:cursor-not-allowed"
          >
            always allow {ask.tool_label || ask.tool}
          </PendingButton>
        )}
        {ask.can_always_server && ask.server && ask.why !== 'serious' && (
          <PendingButton
            disabled={!alwaysWired.wired}
            onClick={() => pendingAct('always', { scope: 'server' })}
            className="rounded-sm px-md py-xs text-body text-fg-faint transition hover:text-fg-muted disabled:cursor-not-allowed"
          >
            always allow {ask.server}
          </PendingButton>
        )}
      </div>
      )}
    </div>
  );
}

export function QueueCard({ item }: { item: AttentionItem }) {
  const sayWired = useWired({ acts: ['say'] });
  return (
    <div data-glass-card className="min-w-0 break-words rounded-md border p-lg" style={{ borderColor: 'var(--accent)' }}>
      <div className="flex items-center gap-sm">
        <span className="font-mono text-label uppercase" style={{ color: 'var(--accent-text)' }}>
          Attention
        </span>
        <span className="text-body text-fg-muted">from: {item.source}</span>
        {item.queued_at ? <span className="ml-auto"><Elapsed since={item.queued_at} /></span> : null}
      </div>
      <div className="mt-sm text-body text-fg">{item.text}</div>
      {sayWired.wired && (
        <div className="mt-sm text-body text-fg-faint">answer by voice, or type below</div>
      )}
    </div>
  );
}
