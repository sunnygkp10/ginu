/**
 * The state's second, non-colour channel (accessibility): colour marks state,
 * but never alone — each shape is distinct in silhouette, not just tint, so
 * state still reads with colour vision switched off. Running a blinking solid dot (in
 * progress), blocked a solid wedge (wants you), unseen a solid dot
 * (new), failed a cross (stopped). Shell adds two: idle a faint hollow ring
 * (at the prompt) and stopped a small muted square (exited cleanly).
 *
 * Shared by the card's state line and the ring's own node tag
 * (Orbital.tsx) — one definition, so the two never drift apart. On a
 * phone, where the card no longer shows unless tapped, the node's own
 * copy is the only place this reads at all.
 */
import { StatusDot } from './StatusDot';
export type GlyphState = 'running' | 'blocked' | 'unseen' | 'failed' | 'idle' | 'stopped';

export function StateGlyph({ state }: { state: GlyphState }): React.ReactNode {
  switch (state) {
    case 'running':
      return <StatusDot size="md" className="vori-glyph-running" />;
    case 'blocked':
      return <svg viewBox="0 0 10 10" style={{ width: '9px', height: '9px', flexShrink: 0 }}>
        <path d="M 5 1 L 9 9 L 1 9 Z" fill="var(--accent)" />
      </svg>;
    case 'unseen':
      return <StatusDot size="md" color="ok" />;
    case 'idle':
      return <StatusDot size="sm" color="fg-faint" hollow />;
    case 'stopped':
      return <span style={{ width: '9px', height: '9px', background: 'var(--fg-muted)', display: 'inline-block', flexShrink: 0 }} />;
    case 'failed':
      return <svg viewBox="0 0 10 10" style={{ width: '9px', height: '9px', flexShrink: 0 }}>
        <line x1="2" y1="2" x2="8" y2="8" stroke="var(--error)" strokeWidth="1.2" strokeLinecap="round" />
        <line x1="2" y1="8" x2="8" y2="2" stroke="var(--error)" strokeWidth="1.2" strokeLinecap="round" />
      </svg>;
  }
}
