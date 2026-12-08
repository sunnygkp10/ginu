/**
 * The post-pair check D2.
 *
 * The relay serves the phone the bundle built for the Mac's version, and
 * says which one on a successful pair. A page left open across a Mac update
 * can be the wrong one; this reloads `/r` once so the relay hands over the
 * right bundle. Silent when either side is empty: the desktop build has no
 * id, and an older relay sends none.
 */

export const UI_RELOAD_FLAG = 'ginu_ui_reloaded';

export function reloadForBundle(
  paired: { ui_bundle?: string },
  own: string = __VORI_UI_BUNDLE__,
  reload: () => void = () => location.replace('/r'),
  storage: Pick<Storage, 'getItem' | 'setItem'> = sessionStorage,
): boolean {
  const theirs = paired.ui_bundle;
  if (!own || !theirs || own === theirs) return false;
  // Once per tab session: if the relay keeps naming another bundle than the
  // one it serves, a second reload would only loop.
  if (storage.getItem(UI_RELOAD_FLAG)) return false;
  storage.setItem(UI_RELOAD_FLAG, '1');
  reload();
  return true;
}
