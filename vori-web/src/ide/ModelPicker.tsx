import { Check } from 'lucide-react';
import { useCallback, useRef, useState } from 'react';
import type { IdeTab, ModelOption } from 'vori-types';
import { AnchoredPopover } from '../components/AnchoredPopover';
import { connection } from '../connection/connection';
import { ICON } from '../components/icons'

/**
 * The footer's model label and the menu it opens. Every row comes from the
 * engine's `models` slice and nothing here names a model: a new one in the
 * registry shows up with no change to this file. An entry whose platform is
 * unavailable is disabled and says why; after a chat's first turn its
 * platform is fixed, so another platform's entries become **New chat on …**.
 */

export function optionLabel(o: ModelOption): string {
  return o.effort ? `${o.model} · ${o.effort}` : o.model;
}

/** What the footer shows for the tab's model. */
export function modelLabel(tab: IdeTab): string {
  if (tab.model !== 'auto') return tab.model;
  const pick = tab.auto_pick?.model;
  return pick ? `Auto · ${pick}` : 'Auto';
}

export function ModelPicker({ tab, options, started, onNewChat }: {
  tab: IdeTab;
  options: ModelOption[];
  /** the chat has had its first turn — its platform is now fixed */
  started: boolean;
  /** open a fresh chat on this entry */
  onNewChat: (o: ModelOption) => void;
}) {
  const [open, setOpen] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const anchor = useRef<HTMLButtonElement>(null);
  const close = useCallback(() => setOpen(false), []);

  const choose = (model: string, o?: ModelOption) => {
    setFailed(null);
    const payload = o
      ? { tab_id: tab.id, model: o.model, effort: o.effort, platform: o.platform }
      : { tab_id: tab.id, model };
    connection?.act('ide_set_model', payload, (ok, why) => {
      if (ok) setOpen(false); else setFailed(why || 'Ginu did not change the model.');
    });
  };

  const platforms = [...new Set(options.map((o) => o.platform))];
  const selected = (o: ModelOption) =>
    tab.model === o.model && (tab.effort ?? '') === o.effort && (!tab.platform || tab.platform === o.platform);

  return (
    <>
      <button
        ref={anchor}
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        title="Change model"
        data-testid="ide-model"
        onClick={() => setOpen((v) => !v)}
        className="shrink-0 cursor-pointer transition hover:text-fg"
      >
        {modelLabel(tab)}
      </button>
      <AnchoredPopover anchor={anchor} open={open} onClose={close} minWidth={240}>
        <div role="menu" aria-label="Model" className="flex flex-col py-2xs" data-testid="ide-model-menu">
          <button
            type="button"
            role="menuitemradio"
            aria-checked={tab.model === 'auto'}
            onClick={() => choose('auto')}
            className="flex items-center gap-sm px-md py-xs text-left text-body text-fg transition hover:bg-bg"
          >
            <span className="flex-1">Auto</span>
            <span className="text-label text-fg-faint">picks per message</span>
            {tab.model === 'auto' && <Check size={ICON.micro} />}
          </button>
          {platforms.map((platform) => (
            <div key={platform} role="group" aria-label={platform}>
              <div className="px-md pt-sm pb-2xs font-mono text-label uppercase text-fg-faint">{platform}</div>
              {options.filter((o) => o.platform === platform).map((o) => {
                const key = `${o.platform}/${o.model}/${o.effort}`;
                const other = started && !!tab.platform && o.platform !== tab.platform;
                if (!o.available) {
                  return (
                    <button
                      key={key} type="button" role="menuitem" disabled data-option={key}
                      className="flex w-full flex-col px-md py-xs text-left text-body text-fg-faint disabled:cursor-not-allowed"
                    >
                      <span>{optionLabel(o)}</span>
                      <span className="text-label">{o.reason}</span>
                    </button>
                  );
                }
                if (other) {
                  return (
                    <button
                      key={key} type="button" role="menuitem" data-option={key}
                      onClick={() => { setOpen(false); onNewChat(o); }}
                      className="flex w-full items-center gap-sm px-md py-xs text-left text-body text-fg-muted transition hover:bg-bg hover:text-fg"
                    >
                      <span className="flex-1">{optionLabel(o)}</span>
                      <span className="text-label text-fg-faint">New chat on {o.platform}</span>
                    </button>
                  );
                }
                return (
                  <button
                    key={key} type="button" role="menuitemradio" aria-checked={selected(o)} data-option={key}
                    onClick={() => choose(o.model, o)}
                    className="flex w-full items-center gap-sm px-md py-xs text-left text-body text-fg transition hover:bg-bg"
                  >
                    <span className="flex-1">{optionLabel(o)}</span>
                    {o.tier && <span className="text-label text-fg-faint">{o.tier}</span>}
                    {selected(o) && <Check size={ICON.micro} />}
                  </button>
                );
              })}
            </div>
          ))}
          {failed && <span role="alert" className="px-md py-xs text-label text-error">{failed}</span>}
        </div>
      </AnchoredPopover>
    </>
  );
}
