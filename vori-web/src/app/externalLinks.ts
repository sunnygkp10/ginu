import { inDesktopShell, tauriCore } from './desktop';

/**
 * External links in the desktop shell.
 *
 * WKWebView silently drops a `target=_blank` navigation, so inside the Tauri
 * shell a plain external link does nothing. The shell's `open_external_url`
 * command (http/https only, parsed in Rust, never a shell) opens it in the
 * OS browser. In a browser tab nothing here acts: the default click stands.
 */

/** The http(s) URL an anchor points at off this origin, or undefined. */
export function externalHref(a: HTMLAnchorElement): string | undefined {
  const raw = a.getAttribute('href');
  if (!raw) return undefined;
  let u: URL;
  try {
    u = new URL(raw, window.location.href);
  } catch {
    return undefined;
  }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') return undefined;
  if (u.origin === window.location.origin) return undefined;
  return u.href;
}

/** Open `url` through the shell. False when there is no shell to ask. */
export function openExternal(url: string): boolean {
  if (!inDesktopShell()) return false;
  const core = tauriCore();
  if (!core) return false;
  core.invoke('open_external_url', { url }).catch(() => { /* refused or older shell */ });
  return true;
}

/** onClick for an anchor: in the shell, route an external http(s) link to
 *  the OS browser; in a browser tab, do nothing. */
export function onExternalLinkClick(e: { preventDefault: () => void; currentTarget: EventTarget }): void {
  if (!inDesktopShell()) return;
  const url = externalHref(e.currentTarget as HTMLAnchorElement);
  if (url && openExternal(url)) e.preventDefault();
}

/** Document-level fallback for any `target=_blank` anchor no component
 *  handles itself. Returns the uninstall function. */
export function installExternalLinkFallback(): () => void {
  const handler = (e: MouseEvent) => {
    if (e.defaultPrevented || e.button !== 0 || !inDesktopShell()) return;
    const a = (e.target as Element | null)?.closest?.('a[target="_blank"]');
    if (!a) return;
    const url = externalHref(a as HTMLAnchorElement);
    if (url && openExternal(url)) e.preventDefault();
  };
  document.addEventListener('click', handler);
  return () => document.removeEventListener('click', handler);
}
