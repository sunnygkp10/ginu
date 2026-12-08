/**
 * One direction of the device picker (plan §D1): "Follow the system", then
 * every device the server listed. Shared by the quick picker and the Devices
 * tab, so it carries no layout of its own beyond the list.
 *
 * Radio semantics, with one deliberate departure: arrow keys move focus and
 * Space/Enter choose. Native radios select on arrow, but a pick here is a
 * device switch — closing and reopening audio streams — and arrowing past
 * three rows must not do that three times.
 */

import { InlineAlert } from '../components/InlineAlert';
import { Check } from 'lucide-react';
import { useRef, type KeyboardEvent } from 'react';
import { Presence } from '../components/Presence';
import { useAudioChoice } from './useAudioChoice';
import type { AudioDeviceRow, AudioKind } from './types';
import { ICON } from '../components/icons'

const TRANSPORT: Record<string, string> = {
  bluetooth: 'Bluetooth', usb: 'USB', hdmi: 'HDMI', displayport: 'DisplayPort',
  airplay: 'AirPlay', thunderbolt: 'Thunderbolt', virtual: 'Virtual', aggregate: 'Aggregate',
};

function secondary(row: AudioDeviceRow): string {
  if (!row.available) return 'not connected';
  return TRANSPORT[row.transport] ?? '';
}

export function DeviceList({ kind, label }: { kind: AudioKind; label: string }) {
  const { choice, supported, wired, switching, asking, refusal, pick } = useAudioChoice();
  const group = useRef<HTMLDivElement>(null);

  if (!supported) return null;
  if (!choice) return <p className="text-body text-fg-muted">Not reported by this server.</p>;

  const rows = (kind === 'input' ? choice.inputs : choice.outputs) ?? [];
  const selected = choice.selected?.[kind] ?? null;
  const systemDefault = rows.find((r) => r.is_default)?.name;
  const locked = !wired || switching || asking;

  const items: Array<{ id: string | null; name: string; note: string }> = [
    { id: null, name: 'Follow the system', note: systemDefault ?? '' },
    ...rows.map((r) => ({ id: r.id, name: r.name, note: secondary(r) })),
  ];

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const radios = Array.from(group.current?.querySelectorAll<HTMLElement>('[role="radio"]') ?? []);
    const at = radios.indexOf(document.activeElement as HTMLElement);
    const step = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1
      : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? -1 : 0;
    if (step === 0 || radios.length === 0) return;
    e.preventDefault();
    radios[(Math.max(at, 0) + step + radios.length) % radios.length].focus();
  };

  // exactly one tab stop: the checked row, else the first
  const checkedIndex = items.findIndex((it) => it.id === selected);
  const stop = checkedIndex >= 0 ? checkedIndex : 0;

  return <div className="space-y-sm">
    <div ref={group} role="radiogroup" aria-label={label} aria-busy={switching || undefined}
         onKeyDown={onKeyDown} className="flex flex-col gap-2xs">
      {items.map((it, i) => {
        const checked = i === checkedIndex;
        return <button key={it.id ?? 'system'} type="button" role="radio" aria-checked={checked}
          tabIndex={i === stop ? 0 : -1} disabled={locked}
          onClick={() => { if (!checked) pick(kind, it.id); }}
          className={`vori-tap-min flex w-full items-center gap-sm rounded-sm border px-md py-sm text-left transition disabled:cursor-not-allowed disabled:opacity-50 ${checked ? 'border-accent' : 'border-line'}`}>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-body text-fg">{it.name}</span>
            {it.note && <span className="block truncate text-label text-fg-muted">{it.note}</span>}
          </span>
          <Check size={ICON.inline} aria-hidden="true" className={`shrink-0 text-accent ${checked ? '' : 'invisible'}`} />
        </button>;
      })}
    </div>
    <Presence>{refusal && <InlineAlert tone="error" bare>{refusal}</InlineAlert>}</Presence>
  </div>;
}
