/**
 * The brand entry screen (remote-web-ui: "it should feel like an app
 * opening"): the first thing bare `/r` shows, before either
 * the camera or a silent rejoin. A full-bleed static mark and one button —
 * nothing here explains anything, because the surface that follows the tap
 * already does (LandingScreen's copy for a fresh pair, ConnectingNotice's
 * for a rejoin).
 *
 * Tapping Connect is the ONLY thing that may ask for the camera: a phone
 * that lands here with no explanation is the moment people refuse the
 * permission prompt, so PairGate never mounts the scanner until this tap
 * (or, on a rejoin, the short auto-advance beat) says to.
 *
 * Deliberately not here: an ⓘ. Same reasoning as LandingScreen — the info
 * panel pulls the markdown renderer in with it, and an unpaired visitor's
 * entry chunk is meant to stay the gate and nothing else.
 */

import { Button } from '../../components/Button';
import { Wordmark } from '../../components/Wordmark';

export function EntryScreen({ onConnect }: { onConnect: () => void }) {
  return (
    <div
      className="flex h-full flex-col items-center justify-center gap-3xl bg-bg px-2xl text-fg"
      style={{ paddingTop: 'env(safe-area-inset-top)', paddingBottom: 'env(safe-area-inset-bottom)' }}
    >
      <div className="flex flex-col items-center gap-md">
        {/* Literal glyphs, not the animated <Face>, so nothing on this
            screen moves. */}
        <span className="font-mono text-display text-fg" aria-hidden>▌ ◉‿◉ ▐</span>
        <Wordmark className="text-fg" height="2em" />
      </div>

      <Button
        variant="primary"
        onClick={onConnect}
        className="w-full max-w-xs"
        style={{ paddingTop: '0.75rem', paddingBottom: '0.75rem' }}
      >
        Connect
      </Button>
    </div>
  );
}
