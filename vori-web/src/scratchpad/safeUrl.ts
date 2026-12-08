/** The one scratchpad URL policy: only http(s) ever becomes a clickable
 *  link or a scannable QR. Anything else (`javascript:`, `data:`,
 *  `vbscript:`, a schemeless string, a value with leading whitespace) is
 *  shown as inert text. QR and link share this check so they cannot drift;
 *  the Python side (`components.url_refusal`) applies the same rule. */
const SAFE_URL_RE = /^https?:\/\//i;

export function isSafeUrl(url: string): boolean {
  return SAFE_URL_RE.test(url);
}
