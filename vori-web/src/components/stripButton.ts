/** The voice row's button treatment, shared so the composer's Attach and Send
 *  are the same control rather than a copy of it. */
/* The strip's three buttons. Below md they are icon-only: the border stays in
 * the box model (so the 46px hit area is unchanged) but is transparent, and
 * hover/press is a soft fill. From md up the outlined look is untouched. */
/* The fill is an inset ::after (38px in the 46px box, so it clears the strip's
 * 48px edges) behind the glyph; the box itself stays 46px for the tap target. */
/* The shape every one of these buttons shares: size, radius, border box, colour, hover. */
export const STRIP_SHAPE = 'vori-tap-min isolate rounded-sm border text-fg-muted transition hover:text-fg p-lg md:p-sm';
export const STRIP_BTN = STRIP_SHAPE + ' '
  + 'border-transparent after:absolute after:inset-[3px] after:-z-10 after:rounded-md after:bg-hover-raised '
  + 'after:opacity-0 after:transition-opacity hover:after:opacity-100 active:after:opacity-100 md:after:hidden';
/* A held switch keeps a resting fill on phone, where the border no longer says so. */
export const MUTED_FILL = ' after:opacity-100';
export const DESK_BORDER = 'md:border-line';
export const PAUSED_BORDER = 'md:border-accent' + MUTED_FILL;


/* The same button with the outline kept at every width — for controls that must
 * read as buttons on a phone too (the composer's Attach and Send). Sized by the
 * control-height token (44 touch below md, 36 above) instead of padding, so the
 * composer's text box can take the very same height. */
const COMPOSER_SHAPE = STRIP_SHAPE.replace(' p-lg md:p-sm', '')
  + ' inline-flex min-h-[var(--control-h)] min-w-[var(--control-h)] items-center justify-center';
export const OUTLINED_BTN = COMPOSER_SHAPE + ' border-line';
export const OUTLINED_ACTIVE = COMPOSER_SHAPE + ' border-accent';
