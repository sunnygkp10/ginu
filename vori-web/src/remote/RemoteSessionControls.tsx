/**
 * Time remaining + Disconnect, for whatever device is actually the
 * remote-connected peer right now — a phone today, a laptop browser
 * tomorrow. Lives in the top bar's single row, on every width (mobile
 * chrome : the second row this used to render below the bar on
 * narrow screens is gone, on a phone, vertical room is the scarcest thing
 * on the page, and a whole strip for a countdown and one button wasn't
 * earning it). It stands in `RemoteChip`'s slot: that chip tells the MAC
 * whether a phone is attached, which is useless to the phone itself — it
 * already knows. This is what the remote client sees there instead.
 *
 * Gated on `useRemoteEnd()`, not `session.remote` — that slice is the
 * MAC's fact ("a peer is attached to my session") and stays true on the
 * Mac's own screen for as long as one is, which is exactly the client this
 * control must never appear on. `useRemoteEnd()` is the one signal that is
 * only ever non-null on the device PairGate itself carried to `connected`,
 * so the desktop app and this control can never end up disagreeing about
 * which screen it belongs on.
 * Icon-only (phone bug): the labelled "Disconnect" button —
 * icon, word, and full chrome — was wide enough on a phone to push the
 * header's notification bell off the row entirely, making it unreachable
 * while connected remotely. Losing the word must not make the control
 * easier to hit by accident, so it keeps the same `--error` colour treatment
 * a destructive action needs, an `aria-label` that still says what it does,
 * a `Tooltip` for anyone on a pointer that can hover it, and the confirm
 * step is unchanged — a mis-tap still asks before it ends anything.
 *
 * The button carries the same pulsing status dot `RemoteChip` shows on
 * the Mac — the one honest "a remote session is live" signal, now sitting
 * on the control that ends it rather than on a plain presence marker.
 * Clicking it never disconnects on its own: `DisconnectConfirm` asks
 * first (type `confirm`), because this takes the mic and speaker away from wherever the
 * person actually is.
 */

import { PowerOff } from 'lucide-react';
import { useState } from 'react';
import { remaining } from '../app/format';
import { Button } from '../components/Button';
import { DisconnectConfirm } from '../components/DisconnectConfirm';
import { Tooltip } from '../components/Tooltip';
import { useSession } from '../store/slices';
import { ICON } from '../components/icons'
import { ROW_RULE } from '../components/Divider';

/** `variant="row"` is the phone's home for this (mobile nav v2 C6): a row on
 *  the More tab with the time left and a labelled danger **Disconnect**,
 *  now that the phone's top bar carries none of it. Both variants go through
 *  the same type-`confirm` dialog — a mis-tap still asks before it ends anything. */
export function RemoteSessionControls({ onEnd, variant = 'icon' }: {
  onEnd: () => unknown;
  variant?: 'icon' | 'row';
}) {
  const [confirming, setConfirming] = useState(false);
  // Defensive default: an older session may not publish `remote` at all
  // (RemoteChip.tsx and Connections.tsx guard the same field the same way).
  const remote = useSession((s) => s.data.remote) ?? { state: '', capability: '', remaining_s: 0 };
  const timeLeft = remote.remaining_s > 0 ? remaining(remote.remaining_s) : null;

  if (variant === 'row') {
    return (
      <div className={`flex min-h-11 items-center gap-md py-md ${ROW_RULE.below}`}>
        <PowerOff size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-muted" />
        <span className="flex min-w-0 flex-1 flex-col">
          <span className="text-body text-fg">Remote session</span>
          <span className="font-mono text-body text-fg-faint">
            {timeLeft ?? 'connected'}
          </span>
        </span>
        <Button variant="danger" size="compact" onClick={() => setConfirming(true)}>Disconnect</Button>
        <DisconnectConfirm open={confirming} onClose={() => setConfirming(false)} onConfirm={onEnd} />
      </div>
    );
  }

  return (
    <span className="flex shrink-0 items-center gap-sm">
      {timeLeft && <span className="font-mono text-body text-fg-muted">{timeLeft}</span>}
      <Tooltip content="disconnect this remote session">
        <button
          type="button"
          aria-label={`disconnect this remote session${timeLeft ? ` — ${timeLeft}` : ''}`}
          onClick={() => setConfirming(true)}
          // `vori-tap-min` is the 44px finger target (mobile-view R6): hit
          // area only, so the button keeps its own size and its place in
          // the row. Icon-only now (phone bug): the labelled
          // version was wide enough to push the bell off a phone header.
          className="vori-tap-min relative flex shrink-0 items-center justify-center rounded-sm p-xs transition hover:bg-hover-raised"
          style={{ color: 'var(--error)' }}
        >
          <PowerOff size={ICON.inline} strokeWidth={1.5} />
          <span
            className="vori-task-pulse absolute right-0.5 top-0.5 h-[5px] w-[5px] rounded-pill"
            style={{ background: 'var(--accent)' }}
          />
        </button>
      </Tooltip>
      <DisconnectConfirm open={confirming} onClose={() => setConfirming(false)} onConfirm={onEnd} />
    </span>
  );
}
