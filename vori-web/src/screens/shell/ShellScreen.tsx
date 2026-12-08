/** A terminal workspace. Route IDs own the split; no terminal is inferred from a missing ID. */
import { InlineAlert } from '../../components/InlineAlert';
import { Terminal, TriangleAlert } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Breadcrumb } from '../../app/crumbs';
import { Button } from '../../components/Button';
import { EmptyState } from '../../components/EmptyState';
import { NotWired } from '../../components/NotWired';
import { SurfaceSkeleton } from '../../components/SurfaceSkeleton';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useReceived, useShells } from '../../store/slices';
import { useWired } from '../../store/wired';
import { Segmented } from '../../components/Segmented';
import { MAX_PANES, routeFor, useCreateShell, useShellFocus, useShellLayout } from './layout';
import { Sheet } from '../../components/Sheet';
import { ShellSplit } from './ShellSplit';
import './shell.css';

export function ShellScreen() {
  const navigate = useNavigate();
  const wired = useWired({ slices: ['shells'] });
  const received = useReceived('shells');
  const { shells = [], groups = [], tmux } = useShells((s) => s.data);
  const layout = useShellLayout();
  const { visible: ids } = layout;
  // only the column counts this width can carry are offered, as on Agents
  const [fits, setFits] = useState(MAX_PANES);
  const options = layout.options.filter((n) => n <= fits);
  const panes = Math.min(layout.panes, Math.max(1, fits));
  const creating = useCreateShell();
  // D1: the route is rewritten to what is actually shown, so a reload shows
  // the same panes and an id that resolved to nothing does not linger
  const ready = wired.wired && Boolean(tmux) && !tmux?.hint && received;
  // Rewrite only when the route holds an id that is not shown (unresolved,
  // lost, duplicate, or past the pane count) or is empty with shells to show;
  // a route that is merely shorter than the count is left alone, so a change
  // that moves the count and the route in two steps is never overwritten
  // half-way. A reload derives the same fill either way.
  const shown = ids.join('+'); const asked = layout.routeIds.join('+');
  const stale = layout.routeIds.some((id) => !ids.includes(id)) || (!layout.routeIds.length && ids.length > 0);
  useEffect(() => { if (ready && stale) navigate(routeFor(shown ? shown.split('+') : []), { replace: true }); }, [ready, stale, shown, asked, navigate]);
  const setPhone = useShellFocus((s) => s.setPhone);
  useEffect(() => { if (!layout.desktop && ready && shown) setPhone(shown.split('+')); }, [layout.desktop, ready, shown, setPhone]);
  // the list is a phone's landing view; the pane takes over once one is open
  if (!layout.desktop && !ids.length) return null;
  let body;
  if (!wired.wired || !tmux) body = <NotWired what="Shell terminals on the Ginu host" />;
  else if (!received) body = <SurfaceSkeleton label="shell" />;
  else if (tmux.hint) body = <EmptyState role="status" icon={<TriangleAlert size={28} className="shell-error" />} heading="Shell needs tmux" description={`${tmux.hint} Install or update tmux on the Ginu host, then return here.`} />;
  else if (!ids.length) body = <EmptyState icon={<Terminal size={32} strokeWidth={1.5} />} heading="A terminal that stays with you" description="Your commands run directly on the Ginu host. Shells keep running when you leave this screen or restart Ginu." action={<>{creating.error && <InlineAlert tone="error" bare>{creating.error}</InlineAlert>}<Button variant="primary" pending={creating.pending} disabled={!creating.wired || creating.pending} onClick={() => creating.create()}>{creating.pending ? 'Opening…' : creating.error ? 'Retry' : 'New shell'}</Button></>} />;
  else body = <ShellSplit ids={ids} columns={panes} onFits={setFits} shells={shells} groups={groups} focused={layout.focused} onFocus={layout.setFocus} onChange={layout.setShown}
    onNewShell={() => creating.create()} onClosePane={(id) => layout.setShown(ids.filter((x) => x !== id))} />;
  return <Sheet level="sheet" className="shell-screen vori-content-enter" data-shell-screen>
    <header className="shell-screen-heading"><Breadcrumb />{options.length > 1 && <span role="group" aria-label="Terminal columns" className="shell-pane-count"><Segmented options={options} value={panes} onChange={layout.setPanes} /></span>}<InfoIcon surface="shell" /></header>
    {body}
  </Sheet>;
}
