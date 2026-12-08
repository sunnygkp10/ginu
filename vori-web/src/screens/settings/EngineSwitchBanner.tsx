import { useState } from 'react';
import type { SettingsSlice } from 'vori-types';
import { Button } from '../../components/Button';
import { Card } from '../../components/Card';
import { InlineAlert } from '../../components/InlineAlert';
import { LoadingLine } from '../../components/Loaders';
import { Presence } from '../../components/Presence';

type Engine = SettingsSlice['engine'];

/** What the backend's `switching.stage` means, as a sentence. A stage this
 *  build does not know (a newer backend) falls back to the generic line. */
function stageText(stage: string | undefined, label: string): string {
  switch (stage) {
    case 'preparing': return 'Getting the handover ready.';
    case 'handover': return 'Writing the handover for the new engine.';
    case 'starting': return `Starting ${label}.`;
    case 'waiting': return `${label} is ready. Moving over at the next pause.`;
    default: return 'This conversation moves over at the next pause.';
  }
}

/**
 * The in-progress status for a live engine switch on Settings > Engine.
 *
 * It shows from the click (`requested`, until the act is acknowledged),
 * through the backend's `engine.switching` (with `stage` where the backend
 * has one), and disappears when the new engine is live. A switch that gave
 * up is `engine.switch_failed`; it stays until the person dismisses it.
 * Every field past `switching.to` is optional: an older backend sends
 * neither, and the banner then says only that the switch is in progress.
 */
export function EngineSwitchBanner({ engine, requested, labelOf }: {
  engine: Engine;
  /** the platform the person just picked, from the click until the act returns */
  requested: string | null;
  labelOf: (id: string) => string;
}) {
  const [dismissed, setDismissed] = useState<string | null>(null);
  const switching = engine.switching ?? null;
  const target = switching?.to || requested || '';
  const failed = engine.switch_failed ?? null;
  const failedKey = failed ? `${failed.to}|${failed.reason}` : null;
  if (target) {
    const label = labelOf(target);
    return <Presence>
      <div data-testid="engine-switch-banner">
        <Card className="flex flex-col gap-2xs">
          <LoadingLine className="text-subhead font-medium text-fg">{`Switching to ${label}…`}</LoadingLine>
          <p className="text-body text-fg-muted">{stageText(switching?.stage, label)}</p>
        </Card>
      </div>
    </Presence>;
  }
  if (failed && failedKey !== dismissed) {
    const live = labelOf(failed.live || engine.platform);
    return <Presence>
      <div data-testid="engine-switch-failed">
        <InlineAlert tone="error"
          action={<Button variant="ghost" size="touch" onClick={() => setDismissed(failedKey)}>Dismiss</Button>}>
          {`Couldn't switch to ${labelOf(failed.to)}: ${failed.reason}. The conversation stays on ${live}.`}
        </InlineAlert>
      </div>
    </Presence>;
  }
  return null;
}
