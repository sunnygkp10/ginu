import { Page } from '../../components/Page';
import { Presence } from '../../components/Presence';
import { EmptyLine } from '../../components/EmptyState';
/**
 * `/extensions/settings` (settingsupdates, task 54; Packs finished by
 * `landingfinal`, task 74) — the gear from any Extensions tab (decision 1:
 * never the overview). Four sections, each filling one of `extlanding`'s
 * (task 8) stub slots:
 *
 * - **Packs**: the three install doors (file, paste, URL — `InstallFlow`),
 *   the export picker (`ExportPicker`, task 32), and the list of installed
 *   packs read off their receipts. That list reads `extensions.packs`
 *   (design §2.9) — the slice field a pack receipt is meant to travel
 *   through, same as every other kind's rows — so it fills in on its own
 *   the moment a `packs` area registers that field; until then it reads
 *   empty, honestly, rather than faking a count.
 * - **Updates**: the global auto-update switch, the update-check
 *   interval (which edits `trigger:update-check` itself — task 51's
 *   `updatecheck` — rather than a setting of its own; "never" disables
 *   the trigger without deleting it), a "check now" button, and last/next
 *   check as plain text.
 * - **Schema**: the auto-migrate switch, with the design's exact
 *   explainer distinguishing it from auto-update, plus an outstanding-
 *   migration count with a one-action link when it's non-zero. Task 53
 *   (`migrateapply`) owns the migrate mechanism and may land after this
 *   screen does; the backend degrades the count to 0 until it has, and
 *   the link is simply absent at zero — no placeholder, no dead button.
 * - **Modified items**: every `modified: true` row across every kind
 *   (task 7's shared `ExtensionRow`, reused rather than a new list),
 *   each with **view diff** and **revert to source** — entirely absent
 *   when there are none, per the decision that a section describing
 *   nothing is worse than no section.
 */
import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import type { ExtensionKind, ExtensionRow as ExtensionRowData } from 'vori-types';
import { ago } from '../../app/format';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Tooltip } from '../../components/Tooltip';
import { connection } from '../../connection/connection';
import { useServerQuery } from '../../connection/query';
import { EnableToggle } from '../../extensions/shared/EnableToggle';
import { ExtensionRow } from '../../extensions/shared/ExtensionRow';
import { RadioGroup } from '../../extensions/shared/RadioGroup';
import { ExportPicker } from '../../extensions/packs/ExportPicker';
import { InstallFlow } from '../../extensions/packs/InstallFlow';
import { useExtensions } from '../../store/slices';
import { useLive } from '../../store/live';
import { Card } from '../../components/Card';
import { ROW_RULE } from '../../components/Divider';

interface ExtSettings {
  auto_update: boolean;
  auto_migrate: boolean;
  check_registered: boolean;
  check_enabled: boolean;
  check_interval_s: number;
  check_interval_preset: string;
  last_check_at: number;
  next_check_at: number;
  outstanding_migrations: number;
}

type IntervalChoice = 'never' | 'hourly' | 'daily' | 'weekly';

const INTERVAL_OPTIONS: { value: IntervalChoice; label: string; note: string }[] = [
  { value: 'never', label: 'never', note: 'pauses the watch — its schedule is kept, not thrown away' },
  { value: 'hourly', label: 'hourly', note: 'checks every hour, while Ginu is running' },
  { value: 'daily', label: 'daily', note: 'the default — once a day, plus catching up on startup' },
  { value: 'weekly', label: 'weekly', note: 'once a week, plus catching up on startup' },
];

function plainTime(epochSeconds: number): string {
  if (!epochSeconds) return 'not yet';
  return new Date(epochSeconds * 1000).toLocaleString();
}

function SectionHeading({ children }: { children: ReactNode }) {
  return <span className="font-mono text-label font-semibold uppercase text-fg-faint">{children}</span>;
}

/** One row of `list_packs()`'s shape (`packs.py`, task 31) — read defensively
 *  since `extensions.packs` is a `Record<string, unknown>[]` on the wire
 *  (vori-types) rather than a typed row, the same way every other unwired
 *  cross-cutting field on this slice is read until its area lands. */
function packField(pack: Record<string, unknown>, key: string): string {
  const v = pack[key];
  return typeof v === 'string' ? v : '';
}

function packItemCount(pack: Record<string, unknown>): number {
  const n = pack.item_count;
  if (typeof n === 'number') return n;
  const items = pack.items;
  return Array.isArray(items) ? items.length : 0;
}

function installedAgo(installedAt: string): string {
  if (!installedAt) return '';
  const ms = Date.parse(installedAt);
  return Number.isNaN(ms) ? '' : ago(Math.floor(ms / 1000));
}

function InstalledPackRow({ pack }: { pack: Record<string, unknown> }) {
  const name = packField(pack, 'name') || packField(pack, 'slug') || 'untitled pack';
  const description = packField(pack, 'description');
  const count = packItemCount(pack);
  const when = installedAgo(packField(pack, 'installed_at'));
  return (
    <div className={`flex flex-col gap-3xs py-sm last:after:hidden ${ROW_RULE.below}`}>
      <div className="flex items-center gap-sm">
        <span className="min-w-0 flex-1 truncate text-subhead text-fg">{name}</span>
        <span className="font-mono text-label text-fg-faint">
          {count} item{count === 1 ? '' : 's'}{when ? ` · installed ${when}` : ''}
        </span>
      </div>
      <Presence>{description && <p className="truncate text-body text-fg-muted">{description}</p>}</Presence>
    </div>
  );
}

function PacksSection() {
  const packs = useExtensions((s) => s.data.packs) ?? [];
  const [installOpen, setInstallOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);

  return (
    <div className="flex flex-col gap-lg">
      <SectionHeading>packs</SectionHeading>
      <div className="flex flex-wrap items-center gap-sm">
        <Button variant="secondary" size="compact" onClick={() => setInstallOpen(true)}>Install pack</Button>
        <Button variant="secondary" size="compact" onClick={() => setExportOpen(true)}>Export pack</Button>
      </div>
      {packs.length === 0 ? (
        <p className="text-body text-fg-faint">nothing installed yet — a pack you install leaves a receipt here.</p>
      ) : (
        <div className="flex flex-col">
          {packs.map((p, i) => (
            <InstalledPackRow key={packField(p, 'slug') || i} pack={p} />
          ))}
        </div>
      )}
      <InstallFlow open={installOpen} onClose={() => setInstallOpen(false)} />
      <ExportPicker open={exportOpen} onClose={() => setExportOpen(false)} />
    </div>
  );
}

function SwitchRow({ label, detail, checked, onToggle, disabled }: {
  label: string;
  detail: string;
  checked: boolean;
  onToggle: (next: boolean) => void;
  disabled?: boolean;
}) {
  return (
    <div className="flex items-center gap-md">
      <EnableToggle enabled={checked} onToggle={onToggle} disabled={disabled} label={label} />
      <div className="flex min-w-0 flex-1 flex-col">
        <span className="font-mono text-body text-fg">{label}</span>
        <span className="text-body text-fg-faint">{detail}</span>
      </div>
    </div>
  );
}

function UpdatesSection({ settings, refetch }: { settings: ExtSettings; refetch: () => void }) {
  const [checkingNow, setCheckingNow] = useState(false);
  const interval: IntervalChoice = !settings.check_enabled
    ? 'never'
    : ((settings.check_interval_preset || 'daily') as IntervalChoice);

  const setAutoUpdate = (value: boolean) => {
    connection.command('ext.settings_set_auto_update', { value }, (ok, why) => {
      if (!ok) useLive.getState().toast(`✕ couldn't change auto-update${why ? ` — ${why}` : ''}`, true);
      refetch();
    });
  };

  const setInterval_ = (choice: IntervalChoice) => {
    connection.command(
      'ext.settings_set_check_interval',
      { preset: choice === 'never' ? null : choice },
      (ok, why) => {
        if (!ok) useLive.getState().toast(`✕ couldn't change the check interval${why ? ` — ${why}` : ''}`, true);
        refetch();
      },
    );
  };

  const checkNow = () => {
    setCheckingNow(true);
    connection.command('ext.settings_check_now', {}, (ok, why, data) => {
      setCheckingNow(false);
      const result = data as { outcome?: string; detail?: string } | undefined;
      if (!ok || result?.outcome === 'error') {
        useLive.getState().toast(`✕ check failed — ${result?.detail ?? why ?? 'unreachable'}`, true);
      } else {
        useLive.getState().toast(result?.detail ?? 'checked');
      }
      refetch();
    });
  };

  return (
    <div className="flex flex-col gap-lg">
      <SectionHeading>updates</SectionHeading>
      <SwitchRow
        label="auto-update"
        detail="off means Ginu tells you and waits; it never silently pulls a newer version of something from its source"
        checked={settings.auto_update}
        onToggle={setAutoUpdate}
      />
      <div className="flex flex-col gap-sm">
        <span className="font-mono text-body text-fg">check interval</span>
        <RadioGroup name="check-interval" options={INTERVAL_OPTIONS} value={interval} onChange={setInterval_} />
      </div>
      <div className="flex flex-wrap items-center gap-md">
        <Button pending={checkingNow} variant="secondary" size="compact" disabled={checkingNow || !settings.check_registered} onClick={checkNow}>
          {checkingNow ? 'Checking…' : 'Check now'}
        </Button>
        <span className="font-mono text-body text-fg-faint">
          last checked {plainTime(settings.last_check_at)} · next {settings.check_enabled ? plainTime(settings.next_check_at) : 'never (paused)'}
        </span>
      </div>
      <p className="text-label text-fg-faint">checks only run while Ginu is running — there is no launch agent behind this.</p>
    </div>
  );
}

function SchemaSection({ settings, refetch }: { settings: ExtSettings; refetch: () => void }) {
  const setAutoMigrate = (value: boolean) => {
    connection.command('ext.settings_set_auto_migrate', { value }, (ok, why) => {
      if (!ok) useLive.getState().toast(`✕ couldn't change auto-migrate${why ? ` — ${why}` : ''}`, true);
      refetch();
    });
  };

  return (
    <div className="flex flex-col gap-lg">
      <SectionHeading>schema</SectionHeading>
      <SwitchRow
        label="auto-migrate"
        detail="brings your own items forward to the format this Ginu speaks, in one revertible commit"
        checked={settings.auto_migrate}
        onToggle={setAutoMigrate}
      />
      <p className="text-body text-fg-muted">
        Auto-update pulls a newer version of an item from someone else&apos;s source. Auto-migrate brings your own
        items forward to the format this Ginu speaks. An update changes what an item does. A migration only changes
        how it is written.
      </p>
      <Presence>{settings.outstanding_migrations > 0 && (
        <Card className="flex items-center gap-md">
          <p className="flex-1 text-body text-fg-muted">
            {settings.outstanding_migrations} item{settings.outstanding_migrations === 1 ? '' : 's'} waiting on a
            migration.
          </p>
          <Button
            variant="secondary"
            size="compact"
            onClick={() => {
              // `ext.migrate_apply` — task 53 (`migrateapply`)'s door, named
              // to match `ext migrate apply` the same way `ext.pack_export`
              // mirrors `ext pack export`. That task owns the mechanism and
              // may register this command after this screen ships; until
              // it does, `outstanding_migrations` reads 0 and this button
              // never renders (see the `> 0` guard above).
              connection.command('ext.migrate_apply', {}, (ok, why) => {
                if (!ok) useLive.getState().toast(`✕ migrate everything failed${why ? ` — ${why}` : ''}`, true);
                refetch();
              });
            }}
          >
            Migrate everything
          </Button>
        </Card>
      )}</Presence>
    </div>
  );
}

function DiffModal({ open, kind, slug, name, onClose }: {
  open: boolean;
  kind: string; slug: string; name: string; onClose: () => void;
}) {
  const [diff, setDiff] = useState<string | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!open) return;
    connection.query<{ diff: string; identical: boolean }>('ext.modified_diff', { kind, slug })
      .then((r) => setDiff(r.identical ? '' : r.diff))
      .catch((e: Error) => setError(e.message || 'could not read the diff'));
  }, [open, kind, slug]);

  return (
    <Dialog open={open} onClose={onClose} size="lg" ariaLabel={`diff for ${name}`} title={<>{name} — against its source</>}
            footer={<Button variant="secondary" size="compact" onClick={onClose}>Close</Button>}>
      <div className="flex flex-col gap-md">
        <Presence>{error && <p className="text-body" style={{ color: 'var(--error)' }}>{error}</p>}</Presence>
        <Presence>{!error && diff === null && <p className="text-body text-fg-faint">reading…</p>}</Presence>
        <Presence>{!error && diff === '' && <EmptyLine>No textual difference from its source</EmptyLine>}</Presence>
        <Presence>{!error && diff && (
          <pre className="max-h-[60vh] overflow-auto rounded-sm border border-edge bg-sunken p-md font-mono text-body text-fg-muted">
            {diff}
          </pre>
        )}</Presence>
      </div>
    </Dialog>
  );
}

const KIND_ROUTE: Partial<Record<ExtensionKind, string>> = {
  agent: 'agents', skill: 'skills', surface: 'surfaces', integration: 'integrations',
  trigger: 'triggers', workflow: 'workflows',
};

function ModifiedRow({ row, onReverted }: { row: ExtensionRowData; onReverted: () => void }) {
  const [diffOpen, setDiffOpen] = useState(false);
  const [reverting, setReverting] = useState(false);
  const hasSource = Boolean(row.source?.url);

  const revert = () => {
    setReverting(true);
    connection.command('ext.modified_revert', { kind: row.kind, slug: row.slug }, (ok, why, data) => {
      setReverting(false);
      const result = data as { reverted?: boolean; reason?: string } | undefined;
      if (!ok) {
        useLive.getState().toast(`✕ revert failed — ${why ?? 'unreachable'}`, true);
      } else if (result?.reverted === false) {
        useLive.getState().toast(result.reason ?? 'nothing to revert');
      } else {
        useLive.getState().toast(`reverted ${row.name} to its source`);
        onReverted();
      }
    });
  };

  const actions = (
    <div className="flex shrink-0 items-center gap-sm pr-2xs">
      <Tooltip content={hasSource ? '' : 'hand-authored, or shipped with Ginu itself — nothing addressable to compare against'}>
        <span className="inline-flex">
          <Button variant="secondary" size="compact" disabled={!hasSource} onClick={() => setDiffOpen(true)}>View diff</Button>
        </span>
      </Tooltip>
      <Tooltip content={hasSource ? '' : 'hand-authored, or shipped with Ginu itself — nothing addressable to revert to'}>
        <span className="inline-flex">
          <Button pending={reverting} variant="secondary" size="compact" disabled={!hasSource || reverting} onClick={revert}>
            {reverting ? 'Reverting…' : 'Revert to source'}
          </Button>
        </span>
      </Tooltip>
    </div>
  );

  return (
    <>
      <ExtensionRow
        name={row.name}
        useWhen={row.use_when}
        products={row.products}
        modified={row.modified}
        updateAvailable={row.update_available}
        enabled={row.enabled}
        badges={<span className="font-mono text-label text-fg-faint">{KIND_ROUTE[row.kind] ?? row.kind}</span>}
        rowExtra={actions}
      />
      <DiffModal open={diffOpen} kind={row.kind} slug={row.slug} name={row.name} onClose={() => setDiffOpen(false)} />
    </>
  );
}

function ModifiedItemsSection() {
  const query = useServerQuery<{ rows: ExtensionRowData[] }>('ext.modified_items', {});
  const rows = query.data?.rows ?? [];
  if (rows.length === 0) return null;

  return (
    <div className="flex flex-col gap-md">
      <SectionHeading>modified items</SectionHeading>
      <div className="flex flex-col">
        {rows.map((r) => (
          <ModifiedRow key={`${r.kind}:${r.slug}`} row={r} onReverted={() => query.refetch()} />
        ))}
      </div>
    </div>
  );
}

export function ExtensionsSettingsScreen() {
  const query = useServerQuery<ExtSettings>('ext.settings', {});

  return (
    <Page gap="loose" scroll header={{ info: <InfoIcon surface="extensions-settings" /> }}>

      <div className="flex max-w-2xl flex-col gap-3xl">
        <PacksSection />
        {!query.data ? (
          <p className="text-body text-fg-faint">reading…</p>
        ) : (
          <>
            <UpdatesSection settings={query.data} refetch={() => query.refetch()} />
            <SchemaSection settings={query.data} refetch={() => query.refetch()} />
          </>
        )}
      </div>

      <ModifiedItemsSection />
    </Page>
  );
}
