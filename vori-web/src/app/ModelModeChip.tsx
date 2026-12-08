/**
 * The two session facts that decide what Ginu does, shown as `<Model> · <Mode>`.
 * The mode is safety-relevant, so it is always in the text. Neither can be
 * switched from here (the model is chosen per engine tier in Settings ›
 * Engine; the mode is switched in Settings › Permissions, with its Full-auto
 * confirm), so this is not a menu: each half is a plain link to the one place
 * it is changed, with no chevron promising a choice that is not offered. A
 * value the server does not report is omitted.
 */

import { Link } from 'react-router-dom';
import { MODE_LABELS, modeId } from '../screens/settings/permissionModes';

function shortModel(model: string): string {
  return model.replace(/^claude-/, '');
}

const LINK = 'vori-tap-min flex items-center rounded-sm px-sm transition hover:bg-hover-raised hover:text-fg';

export function ModelModeChip({ model, rawMode }: { model: string | undefined; rawMode: string | undefined }) {
  const mode = modeId(rawMode);
  if (!model && !mode) return null;
  const modelText = model ? shortModel(model) : null;
  const modeText = mode ? MODE_LABELS[mode] : null;
  return (
    <div role="group" aria-label={`model and permission mode: ${modelText ?? 'model unknown'}, ${modeText ?? 'mode unknown'}`}
      className="flex shrink-0 items-center whitespace-nowrap font-mono text-body text-fg-muted">
      {modelText && (
        <Link to="/settings/engine" aria-label={`Model ${modelText}. Change in Settings, Engine`}
          title="Model — change in Settings › Engine" className={LINK}>{modelText}</Link>
      )}
      {modelText && modeText && <span aria-hidden className="text-fg-faint">·</span>}
      {modeText && (
        <Link to="/settings/permissions" aria-label={`Permission mode ${modeText}. Change in Settings, Permissions`}
          title="Permission mode — change in Settings › Permissions" className={LINK}>{modeText}</Link>
      )}
    </div>
  );
}
