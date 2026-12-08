/**
 * The "say it" hint under an Extensions page's title: the face and the one
 * phrase that does this page's job by voice. Wide screens only; the phone's
 * top bar has no room for it and the empty state repeats it.
 */
export function SayIt({ say }: { say: string }) {
  return (
    <p className="hidden items-center gap-sm font-mono text-body text-fg-faint lg:flex">
      <span className="font-mono text-body font-semibold" style={{ color: 'var(--listening)' }}>◉‿◉</span>
      say it: {say}
    </p>
  );
}
