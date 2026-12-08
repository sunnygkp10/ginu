import type { Config } from 'tailwindcss';
import plugin from 'tailwindcss/plugin';

// frontend-arch §5.5.4: the spacing scale, defined in src/index.css.
// Smallest to largest — the order below is the CASCADE order (see the plugin).
const SPACE_STEPS = ['3xs', '2xs', 'xs', 'sm', 'md', 'lg', 'xl', '2xl', '3xl'];

// Which property each padding / margin / gap utility sets, grouped the way
// Tailwind's own corePlugins group them (a later group beats an earlier one).
const SPACE_GROUPS: Array<Array<[string, string[]]>> = [
  [['p', ['padding']], ['m', ['margin']]],
  [['px', ['padding-left', 'padding-right']], ['py', ['padding-top', 'padding-bottom']],
   ['mx', ['margin-left', 'margin-right']], ['my', ['margin-top', 'margin-bottom']]],
  [['ps', ['padding-inline-start']], ['pe', ['padding-inline-end']], ['pt', ['padding-top']],
   ['pr', ['padding-right']], ['pb', ['padding-bottom']], ['pl', ['padding-left']],
   ['ms', ['margin-inline-start']], ['me', ['margin-inline-end']], ['mt', ['margin-top']],
   ['mr', ['margin-right']], ['mb', ['margin-bottom']], ['ml', ['margin-left']]],
  [['gap', ['gap']]],
  [['gap-x', ['column-gap']], ['gap-y', ['row-gap']]],
];

/**
 * The named spacing utilities (`p-sm`, `gap-md`, `-mt-2xs`, `space-y-lg`).
 *
 * Registered as ordered static utilities rather than through `theme.padding`
 * etc., on purpose: Tailwind emits the rules of one utility sorted by the
 * class NAME, alphabetically, which puts `p-2xl` before `p-2xs` before
 * `p-lg` — so an element carrying two of the same family (a base class plus
 * an override) would silently flip winner when `p-2`/`p-4` became names.
 * Registering each step in scale order keeps "the larger one wins", exactly
 * as the numeric scale behaved. `spacing` itself is left alone: it also feeds
 * w-*, h-*, top-*.
 */
const spaceUtilities = plugin(({ addUtilities, e }) => {
  const v = (step: string) => `var(--space-${step})`;
  for (const group of SPACE_GROUPS) {
    for (const step of SPACE_STEPS) {
      const rules: Record<string, Record<string, string>> = {};
      const negatives: Record<string, Record<string, string>> = {};
      for (const [name, props] of group) {
        rules[`.${e(`${name}-${step}`)}`] = Object.fromEntries(props.map((p) => [p, v(step)]));
        if (name.startsWith('m')) {
          negatives[`.${e(`-${name}-${step}`)}`] = Object.fromEntries(
            props.map((p) => [p, `calc(${v(step)} * -1)`]));
        }
      }
      addUtilities(rules);
      if (Object.keys(negatives).length) addUtilities(negatives);
    }
  }
  for (const step of SPACE_STEPS) {
    addUtilities({
      [`.${e(`space-x-${step}`)} > :not([hidden]) ~ :not([hidden])`]: {
        '--tw-space-x-reverse': '0',
        'margin-right': `calc(${v(step)} * var(--tw-space-x-reverse))`,
        'margin-left': `calc(${v(step)} * calc(1 - var(--tw-space-x-reverse)))`,
      },
      [`.${e(`space-y-${step}`)} > :not([hidden]) ~ :not([hidden])`]: {
        '--tw-space-y-reverse': '0',
        'margin-top': `calc(${v(step)} * calc(1 - var(--tw-space-y-reverse)))`,
        'margin-bottom': `calc(${v(step)} * var(--tw-space-y-reverse))`,
      },
    });
  }
});

/**
 * Tokens only (frontend-arch §5.5). Every colour utility resolves to a CSS
 * variable set by the active theme file in src/themes/; no literal colours
 * exist outside those files (lint: scripts/lint-colors.mjs).
 */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  // §4.8: hover styles only where hovering is real — phones get no
  // sticky hovers (gates every hover: variant behind (hover:hover)).
  future: { hoverOnlyWhenSupported: true },
  theme: {
    colors: {
      transparent: 'transparent',
      current: 'currentColor',
      bg: 'var(--bg)',
      raised: 'var(--bg-raised)',
      sunken: 'var(--bg-sunken)',
      fg: 'var(--fg)',
      'fg-muted': 'var(--fg-muted)',
      'fg-faint': 'var(--fg-faint)',
      accent: 'var(--accent)',
      // the beta tag beside the wordmark: brand orange, not the theme accent
      beta: 'var(--beta)',
      'beta-bg': 'var(--beta-bg)',
      // the accent as a filled surface (app bar, check, badge, selected chip),
      // what sits on it, and the accent as small text or a link (4.5:1)
      'accent-fill': 'var(--accent-fill)',
      'on-accent': 'var(--on-accent)',
      'accent-text': 'var(--accent-text)',
      listening: 'var(--listening)',
      thinking: 'var(--thinking)',
      speaking: 'var(--speaking)',
      muted: 'var(--muted)',
      ok: 'var(--ok)',
      error: 'var(--error)',
      ide: 'var(--ide)',
      // find-in-panel (search design §4.1): every match, and the current one
      find: 'var(--find)',
      'find-current': 'var(--find-current)',
      // refinement §3.2: the sanctioned hover surface and focus colour
      hover: 'var(--bg-hover)',
      // the hover surface for a control sitting ON raised chrome (top
      // bar, nav) — --bg-hover is a step below that surface, not above
      'hover-raised': 'var(--bg-hover-raised)',
      focus: 'var(--border-focus)',
      // design-system redesign §3: the new surface levels, divider, edge and
      // input outline. `hover` above stays on --bg-hover until the pages move;
      // the new soft hover fill is `hover-soft`.
      bar: 'var(--bg-bar)',
      sheet: 'var(--bg-sheet)',
      overlay: 'var(--bg-overlay)',
      // the modal's header and footer band tint (design §4.6)
      band: 'var(--band)',
      line: 'var(--line)',
      edge: 'var(--edge)',
      'control-edge': 'var(--control-edge)',
      // a text field's fill: follows the surface level it sits on (index.css)
      field: 'var(--field-fill)',
      'hover-soft': 'var(--hover)',
    },
    fontFamily: {
      sans: ['Lexend', 'system-ui', 'sans-serif'],
      mono: ['"IBM Plex Mono"', 'ui-monospace', 'monospace'],
      // the Ginu wordmark ONLY (GinuLockup) — never nav, never body
      wordmark: ['Syncopate', 'Lexend', 'system-ui', 'sans-serif'],
    },
    // TYPE: six semantic roles, no numbers. Every size resolves to a token
    // in index.css derived from one base and one ratio, so `--type-scale`
    // moves the whole ramp at once and the proportions are preserved. These
    // are the ONLY text-size utilities that exist — Tailwind's own xs/sm/
    // base/lg scale is replaced, not extended, so `text-sm` fails the build
    // rather than smuggling a hard px value back in. Which role to use for
    // what: frontend-architecture §5.5.
    fontSize: {
      label: ['var(--fs-label)', { lineHeight: '1.4', letterSpacing: '0.08em' }],
      body: ['var(--fs-body)', { lineHeight: '1.6' }],
      subhead: ['var(--fs-subhead)', { lineHeight: '1.45' }],
      heading: ['var(--fs-heading)', { lineHeight: '1.35' }],
      title: ['var(--fs-title)', { lineHeight: '1.25' }],
      display: ['var(--fs-display)', { lineHeight: '1.15' }],
    },
    // SPACE: padding, margin, gap and space-between take the nine named steps
    // (the spaceUtilities plugin below), 0 and px — Tailwind's numeric scale is
    // replaced for these, not extended, so `p-2` compiles to nothing and
    // lint-space.mjs fails it first. `spacing` itself is untouched: it feeds
    // w-*, h-*, top-* and friends, which are sizing, not spacing.
    padding: { 0: '0px', px: '1px' },
    margin: { auto: 'auto', 0: '0px', px: '1px' },
    gap: { 0: '0px', px: '1px' },
    space: { 0: '0px', px: '1px' },
    scrollPadding: { 0: '0px', px: '1px' },
    scrollMargin: { 0: '0px', px: '1px' },
    borderRadius: {
      none: '0',
      sm: 'var(--radius-control)',
      md: 'var(--radius-surface)',
      sheet: 'var(--radius-sheet)',
      raised: 'var(--radius-raised)',
      pill: 'var(--radius-pill)',
    },
    extend: {
      // refinement §4: UI stays under 300ms; exits faster than enters
      transitionDuration: {
        DEFAULT: 'var(--dur-enter)', exit: 'var(--dur-exit)',
        swap: 'var(--dur-swap)', micro: 'var(--dur-micro)', press: 'var(--dur-micro)',
      },
      transitionTimingFunction: {
        DEFAULT: 'var(--ease-enter)',   // enter / expand / layout change
        move: 'var(--ease-move)',       // on-screen movement / morph
      },
      // design-system redesign §3.2: elevation per surface level, and nothing
      // else. The old float/sheet/dialog/panel shadows were deleted in phase 14.
      boxShadow: {
        'elev-bar': 'var(--elev-bar)',
        'elev-sheet': 'var(--elev-sheet)',
        'elev-raised': 'var(--elev-raised)',
        'elev-overlay': 'var(--elev-overlay)',
      },
    },
  },
  plugins: [spaceUtilities],
} satisfies Config;
