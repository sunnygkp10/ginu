/**
 * The type system's six roles, for the places that cannot use a Tailwind
 * class.
 *
 * The ramp itself is defined once in `index.css` (`--type-base`,
 * `--type-ratio`, and the six `--fs-*` tokens derived from them) and
 * exposed as the `text-*` utilities in `tailwind.config.ts`. Almost
 * everything in the app should use those classes and never come here.
 *
 * Two kinds of caller need a number instead:
 *
 * 1. **Canvas and editor libraries** — xterm, Monaco, Mermaid — take a
 *    numeric font size in their own config object and never see a
 *    stylesheet. `typeSize()` measures the live token for them, so they
 *    still follow `--type-scale` rather than pinning a literal.
 * 2. **A component that picks its role at runtime** (the face glyph)
 *    needs the class name as data, which is what `ROLE_CLASS` is for.
 *    Tailwind only sees complete strings, so the map has to spell every
 *    class out — do not build one by interpolation.
 */

export type TypeRole = 'label' | 'body' | 'subhead' | 'heading' | 'title' | 'display';

export const ROLE_CLASS: Record<TypeRole, string> = {
  label: 'text-label',
  body: 'text-body',
  subhead: 'text-subhead',
  heading: 'text-heading',
  title: 'text-title',
  display: 'text-display',
};

/**
 * The rendered px of a role, right now, at the current `--type-scale`.
 *
 * It has to be measured rather than read: the `--fs-*` tokens are
 * `calc()` expressions over other custom properties, and a custom
 * property's computed value is its token stream, not a length —
 * `getPropertyValue('--fs-body')` hands back the literal string
 * "calc(13px * 1)". Assigning it to a real `font-size` is what forces
 * the calc, so that is what this does, on a throwaway span.
 *
 * Call it when a library is (re)configured, not per frame.
 */
export function typeSize(role: TypeRole): number {
  const probe = document.createElement('span');
  probe.style.position = 'absolute';
  probe.style.visibility = 'hidden';
  probe.style.fontSize = `var(--fs-${role})`;
  document.body.appendChild(probe);
  const px = parseFloat(getComputedStyle(probe).fontSize);
  probe.remove();
  return Number.isFinite(px) ? px : 13;
}
