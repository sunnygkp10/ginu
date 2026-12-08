/**
 * The voice indicator: four states, colour + motion (export §2a/2b).
 * The face is the meter — the mouth ramp is the one amplitude signal, and
 * nothing else on screen moves at rest.
 */

import { useEffect, useState } from 'react';
import type { Activity } from 'vori-types';
import { useLive } from '../store/live';
import { ROLE_CLASS, type TypeRole } from '../app/type';
import { prefersReducedMotion } from '../app/reducedMotion';

/** The wire's `Activity` plus one client-only value. `reconnecting` is never
 *  emitted by the server — it means the transport is down and the screen is
 *  showing a held picture rather than the truth (freeze-reconnect.md §4.6).
 *  Not folded into `Activity` itself: that type is generated from the Python
 *  schema and the server has no idea the phone dropped. */
export type DisplayActivity = Activity | 'reconnecting';

export function faceGlyph(activity: DisplayActivity, mouthOpen = 0): string {
  switch (activity) {
    case 'hearing':
    case 'listening':
      return '◉‿◉';
    case 'thinking':
    case 'tool':
      return '◕‿◕';
    case 'speaking': {
      const mouth = mouthOpen > 0.66 ? '◯' : mouthOpen > 0.33 ? '○' : '◡';
      return `◒${mouth}◒`;
    }
    case 'muted':
      return '✕‿✕';
    case 'paused':
      // eyes closed, held — the blink glyph, worn steadily: not broken
      // (that is ✕‿✕), not asleep, just holding where it is
      return '−‿−';
    case 'reconnecting':
      // eyes still open, gone small — not broken (✕‿✕) and not a
      // deliberate pause (−‿−): the app is frozen, not ended
      return '·‿·';
    default:
      return '◉‿◉';
  }
}

/** The state, in plain words rather than the wire's. One table, because the
 *  floating bar and Home's input row must never disagree about what Ginu is
 *  doing — two copies drift the moment a new activity is added. `hearing`
 *  and `listening` are the same thing to a reader: the user is being heard. */
export const STATE_WORD: Record<string, string> = {
  listening: 'LISTENING',
  hearing: 'LISTENING',
  thinking: 'THINKING',
  tool: 'WORKING',
  speaking: 'SPEAKING',
  muted: 'MUTED',
  paused: 'PAUSED',
  reconnecting: 'RECONNECTING',
};

export function stateColorVar(activity: DisplayActivity): string {
  switch (activity) {
    case 'hearing':
    case 'listening':
      return 'var(--listening)';
    case 'thinking':
    case 'tool':
      return 'var(--thinking)';
    case 'speaking':
      return 'var(--speaking)';
    case 'muted':
    case 'reconnecting':
      return 'var(--muted)';
    case 'paused':
      // the one control that is actually toggled gets the accent
      // (pause-spec §5.1); the face carries the same colour so the bar,
      // Home and the button agree
      return 'var(--accent)';
    default:
      return 'var(--listening)';
  }
}

export function Face({ activity, role = 'heading', px, bold = false }: {
  activity: DisplayActivity;
  /** the type role the glyph is sized at — the normal path */
  role?: TypeRole;
  /** geometry escape hatch. The orbital instrument sizes its nucleus face
   *  off the dial radius so the glyph stays inside a circle that zooms;
   *  that is a diagram dimension, not a type role. The only caller that
   *  should ever pass this. */
  px?: number;
  bold?: boolean;
}) {
  const level = useLive((s) => s.level);
  const [blink, setBlink] = useState(false);

  // proof-of-life blink every ~3 s in the cool states; never when muted,
  // paused, or reconnecting (a frozen face must not blink at the user)
  useEffect(() => {
    if (activity === 'muted' || activity === 'paused' || activity === 'reconnecting') return;
    const t = setInterval(() => {
      setBlink(true);
      setTimeout(() => setBlink(false), 140);
    }, 3000);
    return () => clearInterval(t);
  }, [activity]);

  const amplitude = activity === 'speaking' ? (level?.out ?? 0) * 6
    : activity === 'hearing' ? (level?.in ?? 0) * 6 : 0;
  const glyph = blink && activity !== 'speaking'
    ? '−‿−'
    : faceGlyph(activity, Math.min(1, amplitude));

  return (
    <span
      className={`select-none font-mono leading-none ${px === undefined ? ROLE_CLASS[role] : ''}`}
      style={{
        color: stateColorVar(activity), fontSize: px,
        fontWeight: bold ? 600 : 400,
      }}
      aria-label={`Ginu is ${activity}`}
    >
      {glyph}
    </span>
  );
}

/** The plinth: the waveform beside the face — five 4px bars centred on a
 *  midline, up to 16px tall, 3px gap. It tracks amplitude: the user's while hearing, Ginu's
 *  while speaking, a slow drift while thinking, flat when muted. */
export function Plinth({ activity, bars = 5 }: { activity: DisplayActivity; bars?: number }) {
  const level = useLive((s) => s.level);
  const [drift, setDrift] = useState(0);

  useEffect(() => {
    if (activity !== 'thinking' && activity !== 'tool') return;
    // reduced motion: the thinking ripple holds still (the bars keep their resting shape)
    if (prefersReducedMotion()) return;
    const t = setInterval(() => setDrift((d) => (d + 0.02) % 1), 80);
    return () => clearInterval(t);
  }, [activity]);

  // the mic is live while listening too — the meter tracks the user's
  // amplitude the moment they start talking, not only after the gate
  // flips the state to hearing (a dead mic still shows flat: trust rule)
  const amp = activity === 'hearing' || activity === 'listening' ? (level?.in ?? 0)
    : activity === 'speaking' ? (level?.out ?? 0) : 0;

  // Bars centred on a midline: each is centred in a fixed-height box, so a
  // taller bar grows up and down by the same amount. Heights ease with the
  // meter time constants (index.css .vori-wave-bar), which reduced motion
  // switches off.
  const MAX = 16;
  return (
    <span className="inline-flex items-center" style={{ gap: 3, height: MAX }} aria-hidden>
      {Array.from({ length: bars }, (_, i) => {
        let h = 4;
        if (activity === 'hearing' || activity === 'listening' || activity === 'speaking') {
          const falloff = 1 - Math.abs(i - (bars - 1) / 2) / ((bars + 1) / 2);
          h = 4 + Math.round(amp * 46 * falloff);
        } else if (activity === 'thinking' || activity === 'tool') {
          const pos = (i / bars + drift) % 1;
          h = 4 + Math.round(6 * Math.abs(Math.sin(pos * Math.PI * 2)));
        }
        return (
          <span
            key={i}
            className="vori-wave-bar inline-block"
            style={{
              width: 4,
              height: Math.min(h, MAX),
              borderRadius: 'var(--radius-control)',
              background: activity === 'muted' || activity === 'reconnecting'
                ? 'var(--line)' : stateColorVar(activity),
              opacity: activity === 'thinking' || activity === 'tool' ? 0.5 : 0.85,
            }}
          />
        );
      })}
    </span>
  );
}
