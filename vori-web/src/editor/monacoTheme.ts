/**
 * Monaco takes literal colours in its own config object, never a stylesheet,
 * so it reads them off the live theme tokens (design-system redesign §3).
 * One mapping for both editors: the body is a well, the selection is the
 * accent tint, the cursor is the accent, the lines are the divider. `read`
 * resolves a CSS custom property in the scope the editor will sit in.
 */

/**
 * Monaco's standalone themes accept only hex (`#rrggbb` or `#rrggbbaa`) and
 * paint anything else solid red, so a translucent token such as the divider
 * or the hover wash has to be resolved to hex first. The browser does the
 * parsing: it reports any colour as numbers, 0-255 for the rgb forms and
 * 0-1 for `color(...)`. Anything it cannot read comes back empty, which
 * `monacoColors` drops.
 */
export function cssToHex(value: string): string {
  if (!value) return '';
  if (value.startsWith('#')) return value;
  if (typeof document === 'undefined' || !document.body) return '';
  const probe = document.createElement('span');
  probe.style.color = value;
  if (!probe.style.color) return '';
  document.body.appendChild(probe);
  const resolved = getComputedStyle(probe).color;
  probe.remove();
  const n = resolved.match(/-?[\d.]+(?:e-?\d+)?/g)?.map(Number) ?? [];
  if (n.length < 3 || n.some((x) => Number.isNaN(x))) return '';
  const unit = resolved.startsWith('color(');
  const hex = (x: number) => Math.round(Math.min(255, Math.max(0, unit ? x * 255 : x))).toString(16).padStart(2, '0');
  const a = n.length > 3 ? Math.min(1, Math.max(0, n[3])) : 1;
  return `#${hex(n[0])}${hex(n[1])}${hex(n[2])}${a < 1 ? hex(a * (unit ? 1 : 255)) : ''}`;
}

export function monacoColors(
  read: (name: string) => string,
  toHex: (value: string) => string = cssToHex,
): Record<string, string> {
  const colors: Record<string, string> = {
    'editor.background': read('--bg-sunken'),
    'editor.foreground': read('--fg'),
    'editorLineNumber.foreground': read('--fg-faint'),
    'editorLineNumber.activeForeground': read('--fg-muted'),
    'editor.selectionBackground': read('--accent-bg'),
    'editor.inactiveSelectionBackground': read('--hover'),
    'editor.lineHighlightBackground': read('--hover'),
    'editorCursor.foreground': read('--accent'),
    'editorIndentGuide.background1': read('--line'),
    'editorWidget.background': read('--bg-overlay'),
    'editorWidget.border': read('--edge'),
    'scrollbarSlider.background': read('--hover'),
    'scrollbarSlider.hoverBackground': read('--line'),
    'focusBorder': read('--accent'),
  };
  // an unresolved token is dropped, never handed over as an empty string
  return Object.fromEntries(
    Object.entries(colors).map(([k, v]) => [k, toHex(v)]).filter(([, v]) => v));
}
