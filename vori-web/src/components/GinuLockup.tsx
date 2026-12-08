// The header lockup: the face ◉‿◉, GINU set in Syncopate Bold, and (optionally)
// the beta tag. Locked — one word, so the face-to-G gap is the same
// as the gaps between the letters (0.22em tracking), and the face and the name
// share one centre line, which the parent bar makes the bar's own centre.
// Syncopate is for this name ONLY. Its metrics sit high in the line box, so the
// name and face are nudged (in em, so the nudge follows the role size) to put
// the capitals' centre on the face's centre. The beta tag is a separate badge,
// not part of the logo: raised to the top of the name, -ml-[7px] to leave a
// ~3px clear gap (name, face and tag all 0.8x size) after the name's trailing
// letter-spacing.
export function GinuLockup({ beta = false }: { beta?: boolean }) {
  return (
    <>
      <span
        data-ginu-face
        className="font-mono text-label font-semibold uppercase leading-none text-fg"
        style={{ transform: 'translateY(-0.08em)' }}
      >
        ◉‿◉
      </span>
      <span
        data-ginu-name
        className="font-wordmark text-subhead font-semibold uppercase leading-none tracking-[0.22em] text-fg"
        style={{ transform: 'translateY(0.12em)' }}
      >
        Ginu
      </span>
      {beta && (
        <span
          data-ginu-beta
          className="-ml-[7px] select-none rounded-sm border border-beta bg-beta-bg px-[2.4px] py-[0.8px] font-mono font-medium uppercase leading-none tracking-[0.06em] text-beta"
          // Logo artwork, not text: 6.4px (the approved 8px mock x 0.8) x
          // --type-scale, allowlisted in lint-type.
          style={{ fontSize: 'calc(6.4px * var(--type-scale))', transform: 'translateY(-6.4px)' }}
        >
          beta
        </span>
      )}
    </>
  );
}
