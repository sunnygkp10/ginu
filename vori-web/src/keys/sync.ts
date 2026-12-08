import { useSettings } from '../store/slices';
import { dispatcher } from './dispatch';

/**
 * Keep the live key table in step with `settings.keybindings`: apply it now and
 * on every settings change, no reload. An older backend that sends no
 * `keybindings` simply means defaults. Returns the unsubscribe.
 */
export function startKeybindingSync(): () => void {
  const apply = () => { dispatcher.applyOverrides(useSettings.getState().data.keybindings?.overrides); };
  apply();
  return useSettings.subscribe(apply);
}
