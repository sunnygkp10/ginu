/**
 * Everything colour about a Mermaid diagram, in one place: the renderer owns
 * it. The theme tokens go in as `themeVariables`; anything the pushed source
 * tries to say about colour is taken back out first. A model that writes
 * `%%{init: {'theme':'dark'}}%%`, a `style A fill:…` line or a sequence `rect` colour was
 * drawing for the theme it imagined, and in any other theme that is the
 * diagram whose text vanishes. Nothing pushed needs to carry colour, so
 * nothing pushed gets to.
 */

import { isLightTheme } from '../themes/catalog';
import { typeSize } from '../app/type';

/** Directives (`%%{init: …}%%`, which can set the theme, its variables and
 *  its CSS) and the per-element colour statements. Line-anchored so a node
 *  label that happens to start with the word "style" is left alone: Mermaid's
 *  own statements are always the first word on a line. */
export function stripDiagramColours(source: string, rectFill = 'transparent'): string {
  return source
    .replace(/%%\{[\s\S]*?\}%%/g, '')
    .replace(/^[ \t]*(?:style|linkStyle|classDef)\s[^\n]*$/gm, '')
    // sequence diagrams: `rect` followed by a colour in any notation (function, hex, name)
    .replace(/^([ \t]*rect)\s+(?:rgba?\([^)]*\)|#[0-9a-fA-F]{3,8}|[a-zA-Z]+)\s*$/gm, `$1 ${rectFill}`)
    .replace(/\n{3,}/g, '\n\n');
}

/** The theme variables for the current palette. `read` resolves a CSS
 *  custom property in the scope the diagram will be drawn into. */
export function mermaidThemeVariables(read: (name: string) => string, theme: string) {
  const bg = read('--bg-sheet');
  const raised = read('--bg-raised');
  const sunken = read('--bg-sunken');
  const fg = read('--fg');
  const muted = read('--fg-muted');
  const border = read('--line');
  return {
    // `base` derives every colour it is not given from these (and from
    // darkMode, which decides whether it lightens or darkens): the flag has
    // to follow the palette or the derived ones land on the wrong side.
    darkMode: !isLightTheme(theme),
    background: bg,
    primaryColor: raised,
    primaryTextColor: fg,
    primaryBorderColor: border,
    secondaryColor: sunken,
    secondaryTextColor: fg,
    secondaryBorderColor: border,
    tertiaryColor: raised,
    tertiaryTextColor: fg,
    tertiaryBorderColor: border,
    textColor: fg,
    lineColor: muted,
    mainBkg: raised,
    nodeBorder: border,
    nodeTextColor: fg,
    clusterBkg: sunken,
    clusterBorder: border,
    titleColor: fg,
    edgeLabelBackground: bg,
    // sequence
    actorBkg: raised,
    actorBorder: border,
    actorTextColor: fg,
    actorLineColor: muted,
    signalColor: muted,
    signalTextColor: fg,
    labelBoxBkgColor: raised,
    labelBoxBorderColor: border,
    labelTextColor: fg,
    loopTextColor: fg,
    noteBkgColor: sunken,
    noteBorderColor: border,
    noteTextColor: fg,
    activationBkgColor: sunken,
    activationBorderColor: border,
    sequenceNumberColor: bg,
    // diagram labels are body text that happens to be drawn into an SVG, so
    // they take the app's body face, not a code face
    fontFamily: 'Lexend, system-ui, sans-serif',
    fontSize: `${typeSize('body')}px`,
  };
}
