/**
 * The page kit's base stylesheet (htmlpad design §6.4 last row, task 1.8).
 *
 * Injected by `PageFrame` after the token preamble and before the page's
 * own `<style>`, so a page inherits the kit's look and can only refine it
 * with the same tokens. Everything here reads `--doc-*` colours, `--font-*`
 * faces, the six `--fs-*` roles, `--space-*` steps and `--radius-*` — the
 * document contract the scratchpad's markdown uses (index.css "DOCUMENT
 * TOKENS"), so a page and a pushed document read as one system. No literal
 * colour, no font size, no timing: `scripts/test_page_kit_css.py` runs this
 * text through the page validator's own CSS rules.
 *
 * The rules live in `kit.css` beside this file, imported as text: in a .ts
 * string the colour lint reads `box-sizing: border-box` as a Tailwind
 * `border-` utility.
 *
 * What a builder gets (the `build` half of the guide lists the same):
 *
 *   sections   numbered in document order ("01", "02" …) so "section four"
 *              on screen is the fourth <section> in the outline
 *   kit-card   a bordered block; kit-risk-high / -medium / -low mark its
 *              severity by bar weight and a printed label, never by colour
 *              alone (the document palette has no red)
 *   kit-code   code that scrolls sideways inside itself, so a long line
 *              never widens the page; <pre> gets the same
 *   kit-callout, kit-figure, kit-before-after (two columns, one on a phone)
 * Single column at phone width; nothing here is wider than its container.
 * Links cannot be followed: the validator refuses <a>, and if one were ever
 * stored past it, `pointer-events: none` keeps a tap from navigating the
 * frame (measured : a sandboxed frame still navigates itself on
 * a user click).
 */

import kitCss from './kit.css?raw';

export const KIT_CSS: string = kitCss;
