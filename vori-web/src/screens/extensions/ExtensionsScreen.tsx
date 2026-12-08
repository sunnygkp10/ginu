import { Page } from '../../components/Page';
import { Presence } from '../../components/Presence';
/**
 * Extensions, per the export frames: six sections, every one a vault file —
 * Agents · Skills · Triggers · Surfaces · Integrations · Workflows
 * (extensions addendum §7). The six are children in the child column
 * beside the rail (secondary-nav brief, block 10o) — this screen reads
 * `:tab` and renders content only; each carries its ◉‿◉ say-it hint
 * (creation is conversational, the + is the fallback) and its intent
 * footnote. Skills (`skillsui`, task 18), Agents (`agentsread`, task 13),
 * Surfaces (task 24 `surfaceui`), Integrations (`integrationui`, task 28),
 * Triggers (`triggerui`, task 40) and Workflows (`workflowlist`, task 68)
 * each have their own list screen now.
 *
 * An unknown or bare `/extensions/:tab` (a stale link, a typo) resolves
 * to the landing page rather than silently defaulting to `agents` —
 * defaulting hid the fact that the URL didn't name a real tab at all
 * (extlanding brief, decision 1). `TABS`/`INTENT` are exported so the
 * landing page's cards can reuse the same say-it hints rather than a
 * second copy of them.
 */

import { Info } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Navigate, useParams } from 'react-router-dom';
import { SayIt } from '../../extensions/shared/SayIt';
import { useView } from '../../store/view';
import { InfoPanel } from '../../infopanel/InfoPanel';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { NotWired } from '../../components/NotWired';
import { Tooltip } from '../../components/Tooltip';
import { IconButton } from '../../components/IconButton';
import { INTENT, TABS, type Tab } from './intent';
import { AgentsListScreen } from './AgentsListScreen';
import { SkillsListScreen } from './SkillsListScreen';
import { SurfacesList } from '../../extensions/surfaces/SurfacesList';
import { IntegrationsList } from '../../extensions/integrations/IntegrationsList';
import { TriggersList } from '../../extensions/triggers/TriggersList';
import { WorkflowsList } from '../../extensions/workflows/WorkflowsList';
import { ICON } from '../../components/icons'

export { INTENT, TABS, type Tab } from './intent';

export function ExtensionsScreen() {
  const { tab: rawTab } = useParams();
  const setView = useView((s) => s.set);
  const tab: Tab | undefined = TABS.includes(rawTab as Tab) ? (rawTab as Tab) : undefined;
  const [flyoutOpen, setFlyoutOpen] = useState(false);

  // the rail's "last-used tab" persistence (extensionsRail.ts) — only a
  // real tab, reached by picking one, counts as "last-used"
  useEffect(() => {
    if (tab) setView({ extensionsTab: tab });
  }, [tab, setView]);

  if (!tab) return <Navigate to="/extensions" replace />;
  // Every area but Surfaces now has its own screen and its own ⓘ (the
  // shared info-panel system, not this screen's per-tab flyout below) —
  // Surfaces is the one area still rendered inline, in the generic body
  // this function falls through to for it.
  if (tab === 'skills') return <SkillsListScreen />;
  if (tab === 'agents') return <AgentsListScreen />;
  if (tab === 'integrations') return <IntegrationsList />;
  if (tab === 'triggers') return <TriggersList />;
  if (tab === 'workflows') return <WorkflowsList />;
  const intent = INTENT[tab];

  return (
    <Page scroll className="relative" header={{
      info: tab === 'surfaces' ? (
        // the phone's top bar carries it (phoneChrome.ts)
        <span className="hidden md:inline-flex"><InfoIcon surface="extensions-surfaces" /></span>
      ) : (
        <IconButton
          variant="ghost"
          size="compact"
          tooltip={false}
          label="what is this screen"
          aria-expanded={flyoutOpen}
          data-extensions-info-toggle
          onClick={() => setFlyoutOpen((v) => !v)}
          // the phone's top bar carries this page's ⓘ (the area's own surface)
          className="hidden md:inline-flex"
        >
          <Info size={ICON.inline} strokeWidth={1.5} />
        </IconButton>
      ),
      description: <SayIt say={intent.say} />,
    }}>

      {tab === 'surfaces' ? <SurfacesList /> : <NotWired what={`extensions · ${tab} (vault definitions index)`} />}

      <Presence>{intent.paste && (
        <div className="rounded-sm border border-dashed border-line bg-raised px-lg py-sm font-mono text-body text-fg-faint">
          {intent.paste} <Tooltip content="not wired to a backend yet"><span>· import lands in pass two</span></Tooltip>
        </div>
      )}</Presence>

      <div className="max-w-2xl font-mono text-body text-fg-faint">
        {intent.footnote}
      </div>

      {/* was a hand-rolled `<aside>` with no motion at all, and a second
          info-panel implementation beside the shared one (motion audit
          A4). The remaining per-tab bodies in INTENT above are the copy
          this screen already shipped with — docs/info-panel-copy.md flags
          this screen as an open question (one collapsed entry vs. these
          four), unresolved as of this change, so the content moves over
          exactly as it read rather than taking a side. Surfaces (task 24)
          reads its ⓘ from content.ts instead, above — this flyout is
          never opened for that tab; Skills (task 18) left this screen
          entirely and never reaches this flyout either. */}
      {tab !== 'surfaces' && (
        <InfoPanel
          open={flyoutOpen}
          onClose={() => setFlyoutOpen(false)}
          title={`about · ${tab}`}
          ignoreCloseSelector="[data-extensions-info-toggle]"
        >
          <p className="text-body text-fg-muted">{intent.flyout}</p>
          <p className="mt-md text-body text-fg-faint">
            a working default ships in the vault — read it and copy it (pass two)
          </p>
        </InfoPanel>
      )}
    </Page>
  );
}
