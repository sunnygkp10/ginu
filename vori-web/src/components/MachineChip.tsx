/**
 * The machine control — the MachineSwitcher trigger: machine icon · name
 * · 5px liveness dot · ▾ opening the saved-connections list; switch =
 * wholesale reconnect.
 * It is also where "resync" lives, because this menu is already the one
 * place in the app that answers "which server am I talking to, and is it
 * there" — and resync is the same question's repair. Its neighbour, the
 * machine switch, is a `location.reload()`; resync deliberately is not.
 *
 * One placement: the phone's More tab, where configuration lives on a
 * phone (mobile-view R1) — a full-width 44px row in the same grammar as
 * the group rows beneath it; the menu opens under it. The desktop top bar
 * no longer carries it (a desktop app is local and always current); the
 * remote client's top bar has only `ResyncButton`.
 */

import { ChevronDown, Server } from 'lucide-react';
import { useState } from 'react';
import { connection } from '../connection/connection';
import { InfoIcon } from '../infopanel/InfoIcon';
import { useLive } from '../store/live';
import { selectedMachineUrl } from '../store/machines';
import { useView } from '../store/view';
import { useWiredStore } from '../store/wired';
import { ICON } from './icons'
import { Sheet } from './Sheet';
import { ROW_RULE } from './Divider';

// menu rows are a phone tap target too (mobile-view R6): 44px of height
// on a phone, the desktop's own compact row above that breakpoint
const ROW = 'flex min-h-11 items-center px-md py-xs text-left font-mono text-body md:min-h-0';

export function MachineChip() {
  const conn = useLive((s) => s.conn);
  const server = useWiredStore((s) => s.server);
  const machines = useView((s) => s.machines);
  const active = useView((s) => s.activeMachine);
  const set = useView((s) => s.set);
  const [open, setOpen] = useState(false);

  const name =
    server?.machine?.replace(/\.(local|lan)$/, '') ||
    (location.hostname === 'localhost' || location.hostname === '127.0.0.1'
      ? 'this mac'
      : location.hostname);

  const switchTo = (machineId: string) => {
    if (machineId && !selectedMachineUrl(machines, machineId)) { useLive.getState().toast('That saved machine cannot be resolved. Choose another connection.', true); return; }
    set({ activeMachine: machineId });
    location.reload();
  };

  const dot = (
    <span
      className="h-[5px] w-[5px] shrink-0 rounded-pill"
      style={{ background: conn === 'live' ? 'var(--ok)' : 'var(--error)' }}
    />
  );

  return (
    <span className="relative flex flex-col">
      <button
          onClick={() => setOpen((o) => !o)}
          aria-expanded={open}
          className={`flex min-h-11 items-center gap-md py-md text-left ${ROW_RULE.below}`}
        >
          <Server size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-muted" />
          <span className="flex min-w-0 flex-1 flex-col">
            <span className="flex items-center gap-sm text-body text-fg">
              {name}
              {dot}
            </span>
            <span className="font-mono text-body text-fg-faint">
              {conn === 'live' ? 'connected' : conn} · switch or resync
            </span>
          </span>
          <ChevronDown size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-faint" />
        </button>
      {open && (
        <Sheet level="overlay" as="span" className="absolute inset-x-0 top-full z-30 mt-2xs flex flex-col py-2xs">
          <button
            onClick={() => (active === '' ? setOpen(false) : switchTo(''))}
            className={`${ROW} text-fg hover:bg-hover`}
          >
            this machine{active === '' && ' ·'}
          </button>
          {machines.map((m) => (
            <button
              key={m.id}
              onClick={() => (active === m.id ? setOpen(false) : switchTo(m.id))}
              className={`${ROW} max-w-[calc(100vw-2rem)] flex-col !items-start break-words text-fg-muted hover:bg-hover`}
            >
              <span>{m.name}{active === m.id && ' ·'}</span>
              <span className="whitespace-normal text-body text-fg-faint [overflow-wrap:anywhere]">{m.url}</span>
            </button>
          ))}
          <button
            onClick={() => {
              connection.resync();
              setOpen(false);
            }}
            className={`${ROW} ${ROW_RULE.above} text-fg-muted hover:bg-hover`}
          >
            resync
          </button>
          <span className={`${ROW} justify-between gap-sm ${ROW_RULE.above} text-fg-faint`}>
            add machines in Settings › Connections
            <InfoIcon surface="machine" />
          </span>
        </Sheet>
      )}
    </span>
  );
}
