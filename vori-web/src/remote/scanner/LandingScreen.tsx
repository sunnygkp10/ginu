/**
 * The landing screen at bare `/r` (remote PWA §4.1): the one URL on this
 * origin that is stable enough to install to a home screen, because it
 * carries no pairing token to go stale. It says what this is, points the
 * rear camera at the Mac, and hands the first decoded string up.
 *
 * Deliberately not here: an ⓘ. Every other surface in this app carries
 * one, but the info panel pulls the markdown renderer in with it, and
 * main.tsx's whole point is that an unpaired visitor downloads the gate
 * and nothing else. The remote entry in the info panel — read on the Mac,
 * where the panel already ships — carries this surface's explanation
 * instead.
 *
 * The notice, when there is one, is written and owned by PairGate, beside
 * every other thing this gate has to tell someone; this screen only
 * renders it, in the gate's one notice treatment.
 */

import { QrScanner, type ScannerFault } from './QrScanner';
import { acceptScan } from './token';

/** Inside an installed app there is nothing left to install. */
function installed(): boolean {
  return (
    window.matchMedia?.('(display-mode: standalone)').matches === true ||
    (navigator as { standalone?: boolean }).standalone === true
  );
}

export function LandingScreen({
  onFault,
  notice,
}: {
  onFault: (fault: ScannerFault) => void;
  notice: string | null;
}) {
  return (
    <div className="flex w-full max-w-xs flex-col items-center gap-lg">
      <p className="text-center text-body text-fg-muted">
        Point this at the QR code on your computer to take the conversation with you.
      </p>

      {/* A decode goes straight out of the app as a navigation — there is
          no gate state to update, because the gate is about to be built
          again from scratch by the fresh boot. */}
      <QrScanner onDecoded={acceptScan} onFault={onFault} />

      {notice && (
        <span role="alert" className="text-center text-body" style={{ color: 'var(--error)' }}>
          {notice}
        </span>
      )}

      {!installed() && (
        <p className="text-center text-label text-fg-faint">
          Keep it handy: Share → Add to Home Screen in Safari, or Install when Chrome offers it.
        </p>
      )}
    </div>
  );
}
