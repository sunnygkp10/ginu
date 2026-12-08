/**
 * Settings (secondary-nav brief, block 10o): nine groups, one route
 * each — /settings/{appearance, voice, shortcuts, permissions, profile,
 * connections, engine, data, updates} — navigated by the child column beside
 * the rail on desktop. `/settings` redirects to the first group on desktop; on
 * the phone `/settings` IS the full list (mobile nav v2 E1): three iOS-style
 * groups — You, Ginu, Extensions — whose rows each push one page. The
 * machine, Help and feedback rows live on the More tab. This file only
 * routes; the groups live beside it.
 */

import { Page } from '../../components/Page';
import { SectionHeader } from '../../components/Header';
import { Skeleton } from '../../components/SurfaceSkeleton';
import { ChevronRight, LayoutGrid, type LucideIcon } from 'lucide-react';
import { Link, Navigate, useParams } from 'react-router-dom';
import { allChildren, CHILD_SECTIONS, type ChildEntry } from '../../app/sections';
import { useIsDesktop } from '../../app/useBreakpoint';
import { useUpdates } from '../../store/slices';
import { AppearanceGroup } from './Appearance';
import { ConnectionsGroup } from './Connections';
import { DataGroup } from './Data';
import { EngineGroup } from './Engine';
import { PermissionsGroup } from './Permissions';
import { ProfileGroup } from './Profile';
import { ShortcutsGroup } from './Shortcuts';
import { UpdatesGroup } from './Updates';
import { VoiceGroup } from './Voice';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons'
import { ROW_RULE } from '../../components/Divider';

const GROUPS: Record<string, () => JSX.Element> = {
  appearance: AppearanceGroup,
  voice: VoiceGroup,
  shortcuts: ShortcutsGroup,
  permissions: PermissionsGroup,
  profile: ProfileGroup,
  connections: ConnectionsGroup,
  engine: EngineGroup,
  // updates-and-distribution §4.2 — the eighth group, and the one the
  // top-bar chip routes to.
  updates: UpdatesGroup,
  // onboarding design §12.2 — the gate's own choices, kept reachable.
  data: DataGroup,
};

interface PhoneRow { to: string; label: string; desc?: string; icon: LucideIcon; end?: React.ReactNode }

const SETTINGS = CHILD_SECTIONS.find((s) => s.section === 'settings')!.children;
const EXTENSIONS = CHILD_SECTIONS.find((s) => s.section === 'extensions')!;
const byRank = (a: ChildEntry, b: ChildEntry) => (a.phoneRank ?? 0) - (b.phoneRank ?? 0);
const settingsRows = (group: 'you' | 'ginu'): PhoneRow[] => SETTINGS
  .filter((c) => c.phoneGroup === group).sort(byRank)
  .map((c) => ({ to: `/settings/${c.key}`, label: c.label, desc: c.desc, icon: c.icon }));

/** The version waiting, as Updates' row end. No slice yet is a loading
 *  skeleton, not an absent pill: a missing pill would read as "up to date". */
function UpdatePill() {
  const received = useUpdates((s) => s.version >= 0);
  const latest = useUpdates((s) => (s.data.available && s.data.latest !== s.data.dismissed ? s.data.latest : ''));
  if (!received) return <Skeleton label="Checking for updates" inline className="h-4 w-16 shrink-0" />;
  if (!latest) return null;
  return (
    <Tag tone="accent" className="shrink-0">{latest} ready</Tag>
  );
}

function SettingsRows({ title, rows }: { title: string; rows: PhoneRow[] }) {
  return (
    <section aria-label={title} className="flex flex-col">
      <SectionHeader variant="eyebrow" className="pb-2xs">{title}</SectionHeader>
      {rows.map((r) => (
        <Link
          key={r.to}
          to={r.to}
          className={`flex items-center gap-md py-md last:after:hidden ${ROW_RULE.below}`}
          style={{ minHeight: 44 }}
        >
          <r.icon size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-muted" />
          <span className="flex min-w-0 flex-1 flex-col">
            <span className="secondary-nav-label text-body capitalize text-fg">{r.label}</span>
            {r.desc && <span className="secondary-nav-description text-body text-fg-muted">{r.desc}</span>}
          </span>
          {r.end}
          <ChevronRight size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-faint" />
        </Link>
      ))}
    </section>
  );
}

/** the phone list: the whole of Settings, three groups, each row one push.
 *  The title, back arrow and ⓘ are the top bar's (phoneChrome.ts). */
function PhoneIndex() {
  const ginu = settingsRows('ginu').map((r) => (r.to === '/settings/updates' ? { ...r, desc: undefined, end: <UpdatePill /> } : r));
  const extensions: PhoneRow[] = [
    { to: '/extensions', label: 'overview', desc: 'the six areas at a glance', icon: LayoutGrid },
    ...allChildren(EXTENSIONS).map((c) => ({ to: `${EXTENSIONS.base}/${c.key}`, label: c.label, desc: c.desc, icon: c.icon })),
  ];
  return (
    <Page gap="loose" scroll className="vori-bounce">
      <SettingsRows title="You" rows={settingsRows('you')} />
      <SettingsRows title="Ginu" rows={ginu} />
      <SettingsRows title="Extensions" rows={extensions} />
    </Page>
  );
}

export function SettingsScreen() {
  const { group } = useParams();
  const isDesktop = useIsDesktop();
  if (!group) {
    return isDesktop ? <Navigate replace to="/settings/appearance" /> : <PhoneIndex />;
  }
  const Group = GROUPS[group];
  if (!Group) return <Navigate replace to="/settings/appearance" />;
  return <Group />;
}
