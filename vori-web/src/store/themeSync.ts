import { connection } from '../connection/connection';
import { isRemoteClient } from '../remote/connect';
import { useSettings } from './slices';
import { DEFAULT_THEME_PREF } from '../themes/catalog';
import { migrateTheme, useView } from './view';

/**
 * The theme is one setting on the install (`settings.appearance.theme`,
 * vori/appearance.py), not one per screen. This keeps this screen's
 * `view.theme` and that setting in step, both ways:
 *
 * - the setting arrives (or changes) → apply it here. A `system:<family>`
 *   value is shared as the family only; `resolveTheme` still picks the
 *   dark or light half from THIS device's own OS preference.
 * - `view.theme` changes here → send it up, so every other screen follows.
 * - the install has nothing stored yet and this is the desktop with an
 *   explicit local pick → send that up once, so nobody loses theirs. A
 *   phone never seeds it; it adopts whatever the desktop settled on.
 *
 * - the setting holds a retired id (an old backend, or a vault from before
 *   the two-base themes): it is migrated here (view.ts `migrateTheme`) and the
 *   new id is written back once, so the vault stops holding the retired one.
 *
 * An older backend sends no `appearance` key: nothing here runs, and the
 * choice stays device-local exactly as before. Returns the unsubscribe.
 */

/** undefined = this backend predates the setting; null = nothing stored. */
function shared(): string | null | undefined {
  const s = useSettings.getState();
  if (s.version < 0 || !s.data.appearance) return undefined;
  return s.data.appearance.theme ?? null;
}

export function startThemeSync(): () => void {
  let applying = false;

  // retired ids already written back, so a backend that keeps echoing one
  // back is answered once, not on every settings frame
  const wroteBack = new Set<string>();

  const adopt = (theme: string) => {
    const pref = migrateTheme(theme);
    if (pref !== theme && !wroteBack.has(theme)) { wroteBack.add(theme); send(pref); }
    if (pref === useView.getState().theme) return;
    applying = true;
    try { useView.getState().set({ theme: pref }); } finally { applying = false; }
  };

  const send = (theme: string) => {
    connection?.act('appearance_set_theme', { theme }, (ok) => {
      if (ok) return;
      const stored = shared();
      if (typeof stored === 'string') adopt(stored);
    });
  };

  const fromServer = () => {
    const stored = shared();
    if (stored === undefined) return;
    if (typeof stored === 'string') { adopt(stored); return; }
    const local = useView.getState().theme;
    if (local !== DEFAULT_THEME_PREF && !isRemoteClient()) send(local);
  };

  let last = useView.getState().theme;
  const fromHere = () => {
    const theme = useView.getState().theme;
    if (theme === last) return;
    last = theme;
    if (applying || shared() === undefined) return;
    send(theme);
  };

  fromServer();
  const offSettings = useSettings.subscribe(() => { fromServer(); last = useView.getState().theme; });
  const offView = useView.subscribe(fromHere);
  return () => { offSettings(); offView(); };
}
