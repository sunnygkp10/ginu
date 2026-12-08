import { InlineAlert } from '../../components/InlineAlert';
import { Card } from '../../components/Card';
import { SectionHeader } from '../../components/Header';
import { Presence } from '../../components/Presence';
import { Button } from '../../components/Button';
import { TextField } from '../../components/Field';
/** One connection surface: current-session remote controls, then device-local machines. */
import { useState } from 'react';
import { ArrowRight, Plus, Server, Trash2 } from 'lucide-react';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useLive } from '../../store/live';
import { createSavedMachine, machineUrl, selectedMachineUrl } from '../../store/machines';
import { useView } from '../../store/view';
import { RemoteConnections } from './RemoteConnections';
import { GroupPage } from './shared';
import './connections.css';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons'

function Machines() {
  const machines = useView((s) => s.machines), active = useView((s) => s.activeMachine), set = useView((s) => s.set);
  const conn = useLive((s) => s.conn);
  const [name, setName] = useState(''), [url, setUrl] = useState(''), [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const switchTo = (id: string) => {
    if (id && !selectedMachineUrl(machines, id)) { setError('This saved connection cannot be resolved. Remove it and add its address again.'); return; }
    set({ activeMachine: id }); location.reload();
  };
  return <section className="connections-machines hidden md:block" aria-label="Saved machines">
    <header className="connections-heading"><Server size={ICON.nav} className="shrink-0 text-fg-muted" aria-hidden="true" /><div className="space-y-2xs"><SectionHeader>Saved machines</SectionHeader><p className="text-body text-fg-muted">Saved on this device. Switching reloads the app and connects to the selected machine.</p></div></header>
    <Presence>{active && !selectedMachineUrl(machines, active) && <InlineAlert tone="error" bare className="connections-feedback">The selected saved connection is missing or ambiguous. Choose a connection below; Ginu will not switch hosts by itself.</InlineAlert>}</Presence>
    <div className="connections-machine-list">
      <div className="connections-machine"><div className="space-y-2xs"><h3 className="text-subhead text-fg">Default connection</h3><p className="text-body text-fg-muted">The connection this app opened from.</p></div>
        {active === '' ? <Tag>{conn === 'live' ? 'Connected' : 'Selected'}</Tag> : <Button size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" onClick={() => switchTo('')}>Use default<ArrowRight size={ICON.control} aria-hidden="true" /></Button>}
      </div>
      {machines.map((machine) => <div className="connections-machine" key={machine.id} role="group" aria-label={`${machine.name} — ${machine.url}`}>
        <div className="min-w-0 space-y-2xs"><h3 className="text-subhead text-fg">{machine.name}</h3><p className="font-mono text-body text-fg-muted">{machine.url}</p></div>
        <div className="connections-actions">
          {active === machine.id ? <Tag>{conn === 'live' ? 'Connected' : 'Selected'}</Tag> : <Button size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" aria-label={`Switch to ${machine.name} at ${machine.url}`} onClick={() => switchTo(machine.id)}>Switch<ArrowRight size={ICON.control} aria-hidden="true" /></Button>}
          <Button size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm" aria-label={`Remove ${machine.name} at ${machine.url}`} onClick={() => {
            if (machines.filter((row) => row.id === machine.id).length !== 1) { setError('This saved connection is ambiguous and cannot be removed here.'); return; }
            set({ machines: machines.filter((row) => row.id !== machine.id), activeMachine: active === machine.id ? '' : active });
            if (active === machine.id) location.reload(); else setNotice(`${machine.name} removed from this device.`);
          }}><Trash2 size={ICON.control} aria-hidden="true" />{active === machine.id ? 'Remove and use default' : 'Remove'}</Button>
        </div>
      </div>)}
    </div>
    <Card as="form" className="connections-add" noValidate onSubmit={(event) => {
      event.preventDefault(); setNotice('');
      if (!name.trim()) { setError('Enter a name for this machine.'); return; }
      const address = machineUrl(url.trim());
      if (!address) { setError('Enter a full HTTP or HTTPS address, without login details, a query or a fragment.'); return; }
      set({ machines: [...machines, createSavedMachine(name.trim(), address)] }); setName(''); setUrl(''); setError(''); setNotice('Machine saved on this device. Switch to it when you are ready.');
    }}>
      <h3 className="text-subhead text-fg">Add a machine</h3>
      <div className="connections-add-fields">
        <label className="connections-field text-body text-fg">Name<TextField size="touch" value={name} onChange={(event) => setName(event.target.value)} placeholder="Development computer" autoComplete="off" /></label>
        <label className="connections-field text-body text-fg">Server address<TextField size="touch" mono value={url} onChange={(event) => setUrl(event.target.value)} placeholder="HTTP or HTTPS address" type="url" autoComplete="off" spellCheck={false} /></label>
        <Button size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" type="submit"><Plus size={ICON.control} aria-hidden="true" />Add machine</Button>
      </div>
      <p className="text-body text-fg-muted">Saving an address does not connect to it.</p>
      <Presence>{error && <InlineAlert tone="error" bare className="connections-feedback">{error}</InlineAlert>}</Presence>
      <p role="status" className="text-body text-fg-muted">{notice}</p>
    </Card>
  </section>;
}
export function ConnectionsGroup() {
  return <GroupPage icon={<InfoIcon surface="connections" />} description="Reach this computer from your phone, and see the machines Ginu knows."><div className="connections-screen"><RemoteConnections /><Machines /></div></GroupPage>;
}
