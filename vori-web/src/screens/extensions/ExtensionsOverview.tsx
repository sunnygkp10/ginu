import { Page } from '../../components/Page';
import { Presence } from '../../components/Presence';
/**
 * `/extensions` — the landing page (extlanding brief, decision 1; finished
 * by `landingfinal`, task 74): one overview reached three ways (the rail's
 * last-used tab falls back here when nothing exists yet; the breadcrumb
 * root always lands here; the gear never does — it goes straight to
 * `/extensions/settings`). Six area cards, one per child in `sections.ts`'s
 * Extensions manifest, so adding a seventh area later is the same one-line
 * job adding `workflows` was.
 *
 * Counts read `extensions.counts` (design §5.5) — each area's own
 * contribution to the shared façade map — rather than the length of the
 * area's row list, because `counts` is the field every area is contracted
 * to publish (`vori/extensions/__init__.py`'s module docstring) and is
 * real for all six today. A card at zero still renders its say-it hint via
 * the shared kit's `EmptyState` rather than a form or a fake list — the
 * same convention every other zero-item Extensions screen uses.
 *
 * The status strip (design §4, the landing-page spec) reports only what
 * is actually outstanding — a modified item or an available update — and
 * is entirely absent otherwise, never a row of zeroes. Both figures are
 * summed client-side off the rows the six areas already push (`modified`
 * and `update_available` are per-row facts on every kind's `ExtensionRow`,
 * §2.9), so the strip updates the moment a row does, with no new query.
 * `update_available` is hard-coded `false` in every area today (no update
 * machinery lands before task 44+), so that fragment is honestly silent
 * until it does — this is the accurate state, not a stub.
 */

import { Settings } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { ExtensionKind, ExtensionRow, ExtensionsSlice } from 'vori-types';
import { ago } from '../../app/format';
import { CHILD_SECTIONS } from '../../app/sections';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { RAISED_SURFACE } from '../../components/RaisedSurface';
import { useServerQuery } from '../../connection/query';
import { useExtensions } from '../../store/slices';
import { Button } from '../../components/Button';
import { EmptyLine } from '../../components/EmptyState';
import { ExportPicker } from '../../extensions/packs/ExportPicker';
import { InstallFlow } from '../../extensions/packs/InstallFlow';
import { INTENT, type Tab } from './intent';
import { ICON } from '../../components/icons'

const AREAS = CHILD_SECTIONS.find((s) => s.section === 'extensions')?.children ?? [];

/** the overview card's key (plural, `sections.ts`) → `extensions.counts`'
 *  key (singular, `ExtensionKind` — every area's `view()` publishes its
 *  own count under its kind, never its area name). */
const KIND_FOR_AREA: Partial<Record<Tab, ExtensionKind>> = {
  agents: 'agent', skills: 'skill', triggers: 'trigger',
  surfaces: 'surface', integrations: 'integration', workflows: 'workflow',
};

function countFor(data: ExtensionsSlice, key: string): number {
  const kind = KIND_FOR_AREA[key as Tab];
  return kind ? Number(data.counts?.[kind] ?? 0) : 0;
}

/** every kind's rows in one place, purely to sum `modified`/
 *  `update_available` across all six — the same `ITEM_LISTS` the façade
 *  itself enumerates (`vori/extensions/__init__.py`), spelled out here
 *  since the frontend has no reason to import a Python constant. */
const ITEM_LISTS: (keyof ExtensionsSlice)[] = [
  'agents', 'skills', 'triggers', 'integrations', 'workflows', 'surfaces',
];

function allRows(data: ExtensionsSlice): ExtensionRow[] {
  return ITEM_LISTS.flatMap((k) => {
    const v = data[k];
    return Array.isArray(v) ? (v as ExtensionRow[]) : [];
  });
}

interface ExtSettingsCheck { last_check_at: number }

export function ExtensionsOverview() {
  const data = useExtensions((s) => s.data);
  const [installOpen, setInstallOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);

  const settingsQuery = useServerQuery<ExtSettingsCheck>('ext.settings', {});
  const rows = allRows(data);
  const updatesCount = rows.filter((r) => r.update_available).length;
  const modifiedCount = rows.filter((r) => r.modified === true).length;
  const lastCheckAt = settingsQuery.data?.last_check_at ?? 0;
  const showStrip = updatesCount > 0 || modifiedCount > 0;
  const indexChars = data.counts?.index_chars;
  const capped = data.counts?.capped === true;

  return (
    <Page scroll header={{ info: <InfoIcon surface="extensions" /> }}>

      <Presence>{showStrip && (
        <div className={`${RAISED_SURFACE} flex flex-wrap items-center gap-x-sm gap-y-2xs px-lg py-sm text-body text-fg-muted`}>
          {updatesCount > 0 && (
            <Link to="/extensions/settings" className="text-fg transition hover:underline">
              {updatesCount} update{updatesCount === 1 ? '' : 's'} available. Review
            </Link>
          )}
          {updatesCount > 0 && modifiedCount > 0 && <span className="text-fg-faint">·</span>}
          {modifiedCount > 0 && (
            <Link to="/extensions/settings" className="text-fg transition hover:underline">
              {modifiedCount} item{modifiedCount === 1 ? '' : 's'} changed since {modifiedCount === 1 ? 'it was' : 'they were'} installed. Review
            </Link>
          )}
          {lastCheckAt > 0 && (
            <>
              <span className="text-fg-faint">·</span>
              <span className="text-fg-faint">last checked {ago(lastCheckAt)}</span>
            </>
          )}
        </div>
      )}</Presence>

      <Presence>{typeof indexChars === 'number' && (
        <p className="text-body text-fg-muted">
          Ginu names everything installed to the model on every turn: {indexChars.toLocaleString()} characters.
          {capped && ' It is capped, so some of what is installed is no longer being named.'}
        </p>
      )}</Presence>

      {/* the pack buttons and the settings gear share one row */}
      <div className="flex items-center gap-sm">
        <Button variant="secondary" size="compact" onClick={() => setInstallOpen(true)}>Install pack</Button>
        <Button variant="secondary" size="compact" onClick={() => setExportOpen(true)}>Export pack</Button>
        <span className="flex-1" />
        <Link
          to="/extensions/settings"
          aria-label="extensions settings"
          className="vori-tap-min shrink-0 text-fg-faint transition hover:text-fg-muted"
        >
          <Settings size={ICON.inline} strokeWidth={1.5} />
        </Link>
      </div>

      <InstallFlow open={installOpen} onClose={() => setInstallOpen(false)} />
      <ExportPicker open={exportOpen} onClose={() => setExportOpen(false)} />

      <div className="grid auto-rows-fr grid-cols-1 gap-md sm:grid-cols-2 xl:grid-cols-3">
        {AREAS.map(({ key, label, desc, icon: Icon }) => {
          const count = countFor(data, key);
          const intent = INTENT[key as Tab];
          return (
            <Link
              key={key}
              to={`/extensions/${key}`}
              className={`${RAISED_SURFACE} flex flex-col gap-md p-lg transition hover:border-line`}
            >
              <div className="flex items-center gap-sm">
                <Icon size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-faint" />
                <span className="text-subhead font-semibold text-fg">{label.charAt(0).toUpperCase() + label.slice(1)}</span>
                <span className="flex-1" />
                <span className="font-mono text-label text-fg-faint">{count}</span>
              </div>
              <p className="text-body text-fg-muted">{desc}</p>
              {/* a line inside a card, not a dashed box inside a card inside a sheet */}
              {count === 0 && <EmptyLine>Nothing yet. Say it: {intent.say}</EmptyLine>}
            </Link>
          );
        })}
      </div>
    </Page>
  );
}
