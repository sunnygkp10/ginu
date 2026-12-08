/**
 * The microphone level bar (device-picker plan §3.9, task D4). Draws what
 * `useMicLevel` decides; owns no state of its own. Hides itself on a
 * platform that cannot choose devices, and says nothing when this server
 * reports neither the device slice nor a level.
 *
 * `role="meter"`, not announced on every update (no aria-live on the bar);
 * the captions sit in one polite status region, so a state change is read
 * once. A segmented LED meter: SEGMENTS blocks light left to right, green
 * then yellow then red for the last two; unlit blocks stay visible but dim.
 * Reduced motion: the blocks switch with no easing (styles in index.css).
 */

import { useMicLevel } from './useMicLevel';

const SEGMENTS = 12;
const RED = 2;
const YELLOW = 3;

function zone(i: number): 'green' | 'yellow' | 'red' {
  return i >= SEGMENTS - RED ? 'red' : i >= SEGMENTS - RED - YELLOW ? 'yellow' : 'green';
}

export function MicMeter() {
  const m = useMicLevel();
  if (m.state === 'unreported' && m.captions.length === 0) return null;
  const pct = Math.round(m.value * 100);
  const lit = Math.ceil(m.value * SEGMENTS);
  return <div className="space-y-2xs" data-state={m.state}>
    {m.bar && <div className="flex items-center gap-sm">
      <div role="meter" aria-label="Microphone level" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}
           className="flex h-2.5 min-w-0 flex-1 gap-3xs" data-dimmed={m.dimmed ? 'true' : undefined}>
        {Array.from({ length: SEGMENTS }, (_, i) =>
          <span key={i} className="mic-led" data-zone={zone(i)} data-lit={i < lit ? 'true' : 'false'} />)}
      </div>
      {/* visual only: the bar's own state would be noise read aloud every frame */}
      <span className="w-20 shrink-0 text-label text-fg-muted" aria-hidden="true">{m.hearing ? 'Hearing you' : ''}</span>
    </div>}
    <div role="status" className="space-y-2xs">
      {m.captions.map((c) => <p key={c} className="text-label text-fg-muted">{c}</p>)}
    </div>
  </div>;
}
