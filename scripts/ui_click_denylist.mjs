// Shared denylist for any script or agent that clicks through the LIVE app
// (http://localhost:5173 is wired to the real conversation, the real Work
// register and the real task board). A "click everything" pass once paused
// the live conversation, toggled incognito, pressed Run on a Work task and
// removed thirteen entries from the work register — each one a real click.
//
// Anything matching is screenshot-only. Plus the Work-screen controls that
// run or close real work (`done`, "remove … from the register").
//
//   import { DENY_RE, denyLabel, DENY_CHECK_SOURCE } from '../scripts/ui_click_denylist.mjs';
//   if (denyLabel(label)) skip();                      // node side
//   page.evaluate(`(${DENY_CHECK_SOURCE})`)            // page side: pass the element
export const DENY_SRC = String.raw`(pause|unpause|resume|hold the conversation|mute|unmute|microphone|speaker|\bmic\b|voice ?bar|sound devices|end (the )?(session|conversation|call)|close (the )?(session|conversation)|stop (listening|speaking|session)|hang ?up|restart|reload|reboot|new conversation|new chat|clear (the )?conversation|remote|incognito|private|permission|\bmode\b|bypass|plan mode|accept ?edits|auto-?approve|\bmodel\b|engine|switch to|\brun\b|cancel|delete|remove|merge|accept|abandon|reject|approve|deny|discard|archive|kill|terminate|stop|submit|send|retry|redeploy|deploy|sign ?out|log ?out|disconnect|reset|wipe|forget|drag the voice bar|\bdone\b|register)`;

export const DENY_RE = new RegExp(DENY_SRC, 'i');

/** True when a control's accessible text names something that must never be clicked live. */
export const denyLabel = (label) => DENY_RE.test(String(label ?? ''));

/** Source of a function `(element) => boolean`, to run inside the page. It
 *  also refuses anything inside the voice strip or a fixed floating pill. */
export const DENY_CHECK_SOURCE = `(e) => {
  const re = new RegExp(${JSON.stringify(DENY_SRC)}, 'i');
  const lab = (x) => (x.getAttribute('aria-label') || '') + ' ' + (x.textContent || '').trim().slice(0, 80)
    + ' ' + (x.getAttribute('title') || '') + ' ' + (x.getAttribute('data-testid') || '');
  if (re.test(lab(e))) return true;
  if (e.closest('[data-voice-strip],[aria-label="voice"],[aria-label*="voice bar" i],[aria-label*="sound devices" i]')) return true;
  for (let p = e; p; p = p.parentElement) {
    const c = String(p.className || '');
    if (c.includes('rounded-pill') && c.includes('fixed')) return true;
  }
  return false;
}`;

/** Click a Playwright locator, or throw without clicking when it is denied. */
export async function safeClick(locator, opts = {}) {
  const el = await locator.elementHandle({ timeout: opts.timeout ?? 3000 });
  const denied = await el.evaluate(new Function(`return (${DENY_CHECK_SOURCE})`)());
  if (denied) throw new Error(`DENYLIST refused click: ${String(locator)}`);
  await el.click({ timeout: opts.timeout ?? 2000 });
}
