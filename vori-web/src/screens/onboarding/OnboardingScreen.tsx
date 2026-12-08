/**
 * The step router (onboarding design §12.1): renders one of the five
 * screens keyed on `session.onboarding.step`, in place of the app's
 * chrome — no rail, no top bar, no voice bar, because a first run is not
 * a session yet. `App.tsx` mounts this instead of its usual tree
 * whenever the step is non-empty.
 *
 * `'gate'` here is the terminal-started/browser-tab path (§2.1): the
 * desktop app's pre-session gate is `Loading.tsx`'s, rendered before this
 * component — or any socket — exists at all. Both render the same `Gate`,
 * which tells the two doors apart on its own.
 */

import { CrossFade } from '../../app/motion';
import { useSession } from '../../store/slices';
import { Engine } from './Engine';
import { Finish } from './Finish';
import { Gate } from './Gate';
import { Import } from './Import';
import { Prereqs } from './Prereqs';

export function OnboardingScreen() {
  const step = useSession((s) => s.data.onboarding?.step) || 'gate';

  return (
    <div className="flex h-full flex-col overflow-hidden bg-bg text-fg">
      <CrossFade id={step} className="h-full min-h-0 flex-1 overflow-y-auto" fadeIn={false}>
        {step === 'prereqs' ? <Prereqs />
          : step === 'engine' ? <Engine />
          : step === 'import' ? <Import />
          : step === 'finish' ? <Finish />
          : <Gate />}
      </CrossFade>
    </div>
  );
}
