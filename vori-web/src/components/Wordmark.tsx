// The drawn "Ginu" wordmark (ginu-logo/01-companion-v2/02-round-heavy, the
// one-colour cut). Strokes are currentColor, so it takes whatever text colour
// the parent sets and follows every theme, gradient on or off. Size is in em
// so it scales with the surrounding role, never a font size of its own.
// The face mark beside it is not part of this component.
export function Wordmark({ height = '1.6em', className = '' }: { height?: string; className?: string }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 252 100"
      role="img"
      aria-label="Ginu"
      className={`inline-block shrink-0 ${className}`}
      style={{ height, width: 'auto', aspectRatio: '252 / 100' }}
    >
      <title>Ginu</title>
      <g transform="translate(0 5) scale(.86)">
        <path d="M72 23 A35 35 0 1 0 85 56 H68" fill="none" stroke="currentColor" strokeWidth="19" strokeLinecap="round" strokeLinejoin="round" />
      </g>
      <g fill="none" stroke="currentColor" strokeWidth="15" strokeLinecap="round" strokeLinejoin="round">
        <path d="M98 41 V80" />
        <path d="M122 80 V41 M122 55 C122 34 162 32 162 57 V80" />
        <path d="M188 41 V62 C188 86 228 86 228 62 V41 M228 62 V80" />
      </g>
      <circle cx="98" cy="22" r="7.5" fill="currentColor" />
    </svg>
  );
}
