/**
 * Shared spacing-utility matcher for the Phase 12 codemods and counts.
 * A utility is: optional variant prefixes, optional "-" (negative margin),
 * a spacing family, "-", then a Tailwind step ("2", "1.5", "px", "[7px]").
 */
export const SCALE = {
  '0.5': '3xs', '1': '2xs', '1.5': 'xs', '2': 'sm', '3': 'md',
  '4': 'lg', '5': 'xl', '6': '2xl', '8': '3xl',
};
export const SNAP = { '2.5': null, '3.5': null, '7': '2xl', '10': '3xl', '12': '3xl', '16': '3xl', '20': '3xl', '24': '3xl' };
export const GAP_FAMILIES = ['gap-x', 'gap-y', 'gap', 'space-x', 'space-y'];
export const PM_FAMILIES = [
  'px', 'py', 'pt', 'pr', 'pb', 'pl', 'ps', 'pe', 'p',
  'mx', 'my', 'mt', 'mr', 'mb', 'ml', 'ms', 'me', 'm',
  'scroll-px', 'scroll-py', 'scroll-pt', 'scroll-pr', 'scroll-pb', 'scroll-pl', 'scroll-p',
  'scroll-mx', 'scroll-my', 'scroll-mt', 'scroll-mr', 'scroll-mb', 'scroll-ml', 'scroll-m',
];
export const RE = (families) => new RegExp(
  `(?<![\\w\\-.\\[/])((?:[a-z0-9\\-_\\[\\]&>*=()]+:)*)(-?)(${families.join('|')})-(\\[[^\\]\\s]+\\]|[0-9]+(?:\\.5)?|px)(?![\\w.\\-\\[/%])`,
  'g');
