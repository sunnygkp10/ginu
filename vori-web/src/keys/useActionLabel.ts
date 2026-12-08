import { useMemo } from 'react';
import { useSettings } from '../store/slices';
import { displayChord } from './chord';
import { effectiveBindings } from './conflicts';
import { dispatcher } from './dispatch';

/**
 * The chord an action is bound to RIGHT NOW, as text for a tooltip or a help
 * line — the user's override if they rebound it, else the default. `null` when
 * the action is unbound or the id does not resolve.
 */
export function useActionLabel(id: string): string | null {
  const overrides = useSettings((s) => s.data.keybindings?.overrides);
  return useMemo(() => {
    const chord = effectiveBindings(dispatcher.platform, overrides).bindings[id];
    return chord ? displayChord(chord, dispatcher.platform) : null;
  }, [id, overrides]);
}
