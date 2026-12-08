/**
 * EchoRecheckNotice: the visible half of the echo re-check offer. Ginu asks
 * out loud too, but the speech may be the very thing that is broken, so the
 * same question sits here with its buttons. Driven only by
 * `machine.echo_recheck`; answering goes through the two acts and the slice
 * clearing is what dismisses it.
 */

import { InlineAlert } from './InlineAlert';
import { useState } from 'react';
import { connection } from '../connection/connection';
import { useMachine } from '../store/slices';
import { useWired } from '../store/wired';
import { Button } from './Button';

export function EchoRecheckNotice() {
  const offer = useMachine((s) => s.data.echo_recheck);
  const wired = useWired({ acts: ['echo_recheck_accept', 'echo_recheck_decline'] }).wired;
  const [sent, setSent] = useState(false);
  if (!offer || !wired) return null;
  const checking = offer.state === 'checking';
  const answer = (act: 'echo_recheck_accept' | 'echo_recheck_decline') => {
    setSent(true);
    connection.act(act, {}, () => setSent(false));
  };
  return (
    <div className="pointer-events-none fixed inset-x-0 bottom-36 z-50 flex justify-center px-lg md:bottom-20">
      <InlineAlert tone="warning" role="alert" className="pointer-events-auto max-w-xl bg-raised" stacked
        action={!checking ? (
          <div className="flex gap-sm">
            <Button variant="primary" size="compact" pending={sent} onClick={() => answer('echo_recheck_accept')}>Re-check</Button>
            <Button variant="ghost" size="compact" disabled={sent} onClick={() => answer('echo_recheck_decline')}>Not now</Button>
          </div>
        ) : undefined}>
        {checking
          ? 'Re-checking echo cancellation — a short test sound is playing.'
          : "Echo cancellation doesn't seem to be working: Ginu keeps hearing its own voice. Re-checking plays a short test sound."}
      </InlineAlert>
    </div>
  );
}
