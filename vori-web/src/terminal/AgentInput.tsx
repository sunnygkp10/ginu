import { Divider } from '../components/Divider';
import { IconButton } from '../components/IconButton';
/**
 * The type-to-agent footer (routing brief, block 10i): one
 * component, wherever an agent's `Term` renders — the agents screen's card
 * and the scratchpad's agent panel both show the same agent, so both get
 * the same way to talk to it. `agent_send` is the act either surface uses;
 * there is no scratchpad-only send path to keep in sync with this one.
 */

import { Keyboard } from 'lucide-react';
import { useState } from 'react';
import { pendingAct } from '../components/pendingAction';
import { useWired } from '../store/wired';
import { ICON } from '../components/icons'
import { TextField } from '../components/Field';

/** A message between the tap and the agent's answer. It lives here only
 *  until the ack: on success the server has echoed it into the agent's own
 *  stream (vori/workers.py `_echo_sent`) and that line takes over; on failure
 *  it stays, marked, because nothing was echoed and it must not look sent. */
interface Outgoing { text: string; failed: string | null }

export function AgentInput({ label, role }: { label: string; role?: string }) {
  const wired = useWired({ acts: ['agent_send'] });
  const [text, setText] = useState('');
  const [out, setOut] = useState<Outgoing | null>(null);
  const deliver = (t: string) => {
    setOut({ text: t, failed: null });
    return pendingAct('agent_send', { label, text: t }, (ok, why) => {
      if (ok) { setOut(null); return; }
      setOut({ text: t, failed: why || 'The message could not be delivered.' });
    });
  };
  const send = () => {
    const t = text.trim();
    if (!t) return;
    setText('');
    return deliver(t);
  };
  return (
    <>
    {out && (
      <>
      <Divider placement="row" />
      <div role={out.failed ? 'alert' : 'status'} data-testid="outgoing"
           className="shrink-0 px-lg py-sm font-mono text-body">
        <div className="font-semibold" style={{ color: 'var(--you)' }}>▌ you  sent to {role || label}</div>
        <div className="whitespace-pre-wrap" style={{ color: 'var(--you)' }}>{out.text}</div>
        {out.failed ? (
          <div className="mt-2xs flex items-center gap-md text-label text-error">
            <span>Not delivered — {out.failed}</span>
            <button type="button" onClick={() => deliver(out.text)} className="text-fg underline">Retry</button>
            <button type="button" onClick={() => { setText(out.text); setOut(null); }}
                    className="text-fg-muted underline">Edit</button>
          </div>
        ) : (
          <div className="mt-2xs text-label text-fg-faint">sending…</div>
        )}
      </div>
      </>
    )}
    <Divider placement="row" />
    <div className="flex items-center gap-sm px-lg py-sm">
      <Keyboard size={ICON.inline} strokeWidth={1.5} className="shrink-0 text-fg-faint" />
      <TextField
        mono
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => e.key === 'Enter' && send()}
        placeholder={`type to ${label}: routed through Ginu`}
        disabled={!wired.wired}
        className="flex-1"
      />
      <IconButton
        variant="ghost"
        size="compact"
        label={`send to ${label}`}
        tooltip={false}
        disabled={!wired.wired || !text.trim()}
        onClick={send}
        className="shrink-0 font-mono"
      >
        ▸
      </IconButton>
    </div>
    </>
  );
}
