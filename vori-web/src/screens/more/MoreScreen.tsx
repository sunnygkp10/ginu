/**
 * More tab (mobile nav v2 C6): the person and this session on a phone, in
 * `v2/profile.html`'s order — the account row, then this session (the machine
 * and, on a remote client, the remote session with Disconnect), then Help,
 * Send feedback and Report a bug, then Settings, which holds everything else.
 * On desktop the route is not a page and replaces itself with
 * /settings/profile.
 *
 * The iPhone app shows name and avatar only (identity §2.8): the sign-in
 * sub-line is gated on the shell marker, never on width, exactly as
 * AccountRow is. The row still links — /settings/profile renders no sign-in
 * there.
 */

import { SectionHeader } from '../../components/Header';
import { Skeleton } from '../../components/SurfaceSkeleton';
import { ChevronRight, SlidersHorizontal } from 'lucide-react';
import { Link, Navigate } from 'react-router-dom';
import { useAccount, doorLabel } from '../../account/account';
import { isNativeIOSShell } from '../../app/platform';
import { useIsDesktop } from '../../app/useBreakpoint';
import { Avatar } from '../../components/Avatar';
import { MachineChip } from '../../components/MachineChip';
import { FeedbackBugSettingsRow, FeedbackSettingsRow } from '../../feedback/FeedbackModule';
import { HelpSettingsRow } from '../../help/HelpEntry';
import { RemoteSessionControls } from '../../remote/RemoteSessionControls';
import { useRemoteEnd } from '../../remote/endContext';
import { useProfile, useUpdateAvailable } from '../../store/slices';
import { BRAND } from '../../brand';
import { Page } from '../../components/Page';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons'
import { ROW_RULE } from '../../components/Divider';

function Group({ title, children }: { title?: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col" aria-label={title}>
      {title && <SectionHeader variant="eyebrow" className="pb-2xs">{title}</SectionHeader>}
      {children}
    </section>
  );
}

/** the sub-line under the name: never a guess — a placeholder until the host
 *  has answered, and absent entirely in the iOS shell */
function AccountSubline() {
  const { view } = useAccount();
  if (view.kind === 'checking') {
    return <Skeleton label="Loading account" inline className="h-4 w-32" />;
  }
  const text = view.kind === 'signed-in'
    ? view.doors.length ? `signed in · ${view.doors.map((d) => doorLabel(d)).join(', ')}` : 'signed in'
    : view.kind === 'unreachable' ? `signed in · could not reach ${BRAND.site.host}`
    : 'not signed in';
  return <span className="truncate font-mono text-body text-fg-faint">{text}</span>;
}

function AccountRow() {
  const received = useProfile((s) => s.version >= 0);
  const name = useProfile((s) => s.data.fields?.find((f) => f.key === 'name')?.value);
  const ios = isNativeIOSShell();
  return (
    <Link to="/settings/profile" className={`flex items-center gap-md py-md ${ROW_RULE.below}`} style={{ minHeight: 44 }}>
      <Avatar size={44} />
      <span className="flex min-w-0 flex-1 flex-col gap-3xs">
        {received
          ? <span className="truncate text-body text-fg">{name || 'Your profile'}</span>
          : <Skeleton label="Loading name" inline className="h-4 w-24" />}
        {!ios && <AccountSubline />}
      </span>
      <ChevronRight size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-faint" />
    </Link>
  );
}

function SettingsRow() {
  const update = useUpdateAvailable();
  return (
    <Link to="/settings" className={`flex items-center gap-md py-md ${ROW_RULE.below}`} style={{ minHeight: 44 }}>
      <SlidersHorizontal size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-muted" />
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="text-body text-fg">Settings</span>
        <span className="font-mono text-body text-fg-faint">voice, appearance, extensions…</span>
      </span>
      {update && (
        <Tag tone="accent" className="shrink-0">update</Tag>
      )}
      <ChevronRight size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-faint" />
    </Link>
  );
}

export function MoreScreen() {
  const isDesktop = useIsDesktop();
  const end = useRemoteEnd();
  if (isDesktop) return <Navigate replace to="/settings/profile" />;
  return (
    <Page scroll gap="loose" className="vori-bounce" data-more-tab>
      <AccountRow />
      <Group title="This session">
        <MachineChip />
        {end && <RemoteSessionControls onEnd={end} variant="row" />}
      </Group>
      <Group title="Help">
        <HelpSettingsRow />
        <FeedbackSettingsRow />
        <FeedbackBugSettingsRow />
      </Group>
      <SettingsRow />
    </Page>
  );
}
