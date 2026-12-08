/**
 * How the app finds out it is running inside a live remote session, and
 * how it ends one.
 *
 * `PairGate` puts its end routine here around the app it renders on the
 * `connected` screen; the disconnect button in the top bar reads it. The
 * value is null wherever there is no `PairGate` — which is every desktop —
 * so the button and the machine chip it replaces both key off exactly one
 * fact, and no screen has to remember which one to show.
 *
 * Its own module, with no component and no icon import, so the gate's
 * chunk stays what main.tsx promises: an unpaired visitor downloads the
 * pairing screen and nothing else.
 */

import { createContext, useContext } from 'react';

export const RemoteEndContext = createContext<(() => void | Promise<void>) | null>(null);

/** The live remote session's end routine, or null when there isn't one. */
export function useRemoteEnd(): (() => void | Promise<void>) | null {
  return useContext(RemoteEndContext);
}
