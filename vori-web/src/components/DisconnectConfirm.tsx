import { InlineAlert } from './InlineAlert';
import { TextField } from './Field';
import { useEffect, useRef, useState } from 'react';
import { useAction } from '../keys/useAction';
import { ConfirmDialog } from './ConfirmDialog';

const WORD = 'confirm';

/** The one confirm step every control that ENDS a remote connection goes
 *  through (phone top bar, frozen overlay, desktop Settings › Connections).
 *  Re-pairing needs the QR at the computer, so a mis-tap from across town
 *  is expensive: the button stays disabled until `confirm` is typed.
 *  `onConfirm` may return a promise; the button spins until it settles,
 *  then the dialog closes. Cancel, Escape and the backdrop change nothing. */
export function DisconnectConfirm({ open, onClose, onConfirm }: {
  open: boolean;
  onClose: () => void;
  onConfirm: () => unknown;
}) {
  const [typed, setTyped] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const inFlight = useRef(false);
  const ready = typed.trim().toLowerCase() === WORD;

  useEffect(() => { if (open) { setTyped(''); setError(''); } }, [open]);
  // Escape goes through the overlay registry like every other dialog; it is
  // ignored while the disconnect is in flight.
  useAction('overlay.close', () => { if (!inFlight.current) onClose(); }, { enabled: open });

  const confirm = () => {
    if (!ready || inFlight.current) return;
    inFlight.current = true;
    setPending(true);
    setError('');
    // A rejected promise is a refusal: the session is NOT ended, so the
    // dialog stays up and says why rather than closing as if it had worked.
    const refused = (e: unknown) => { inFlight.current = false; setPending(false); setError(e instanceof Error && e.message ? e.message : 'Could not disconnect. Try again.'); };
    const done = () => { inFlight.current = false; setPending(false); onClose(); };
    try {
      const result = onConfirm();
      if (result && typeof (result as PromiseLike<unknown>).then === 'function') {
        void Promise.resolve(result).then(done, refused);
      } else done();
    } catch { done(); }
  };

  return (
    <ConfirmDialog open={open} onClose={() => { if (!inFlight.current) onClose(); }}
                   ariaLabel="disconnect the remote session"
                   title="Disconnect the remote session?"
                   // top-anchored below md so the on-screen keyboard never covers the field
                   overlayClassName="p-lg max-md:items-start max-md:pt-3xl"
                   asForm variant="danger" confirmLabel="Disconnect"
                   pending={pending} confirmDisabled={!ready} onConfirm={confirm}>
      <p className="text-body text-fg-muted">
        You&rsquo;ll need the QR code at your computer to reconnect.
      </p>
      <label className="flex flex-col gap-2xs text-body text-fg-muted">
        <span>Type <span className="font-mono text-fg">{WORD}</span> to continue</span>
        <TextField
          autoFocus
          value={typed}
          disabled={pending}
          onChange={(e) => setTyped(e.target.value)}
          autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false}
          enterKeyHint="go"
          className="w-full" mono
        />
      </label>
      {error && <InlineAlert tone="error" bare>{error}</InlineAlert>}
    </ConfirmDialog>
  );
}
