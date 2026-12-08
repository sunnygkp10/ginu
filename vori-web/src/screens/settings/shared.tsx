/** Pieces the eight settings groups share (secondary-nav brief: one route
 *  per group, `SettingsScreen` only routes). */

import { SectionHeader } from '../../components/Header';
import { ErrorBoundary } from '../../components/ErrorBoundary';
import { Page } from '../../components/Page';
import { Tooltip } from '../../components/Tooltip';
import { ROW_RULE } from '../../components/Divider';

/** A settings screen is a list of independent rows (workers, model tier,
 *  context swap, keep-warm; voice, speech, listening; ...) — one dead
 *  row should not take the other nine down with it, so the boundary
 *  sits here, once, rather than inside each group's own file. */
export function Section({ title, note, children }: {
  title: string; note?: string; children: React.ReactNode;
}) {
  return (
    <section className="flex flex-col gap-md">
      <div className="flex items-baseline gap-md">
        <SectionHeader variant="eyebrow">
          {title}
          {note && <span className="font-normal"> · {note}</span>}
        </SectionHeader>
      </div>
      <ErrorBoundary surface={title} compact>{children}</ErrorBoundary>
    </section>
  );
}

/** Settings use the available content column, including on wide windows.
 *  Keep the shared padding and let each group's responsive layout reflow. */
export const GROUP_MEASURE = 'w-full';

/** A group page: the shared PageHeader (the route's breadcrumb is the title,
 *  then one line saying what the group is for, `icon` the InfoIcon) and then
 *  its sections. Groups pass `description` instead of drawing a title, slogan
 *  or icon tile of their own. */
export function GroupPage({ children, icon, description, actions }: {
  children: React.ReactNode; icon?: React.ReactNode; description?: string; actions?: React.ReactNode;
}) {
  return (
    <Page data-tour-region gap="loose" scroll className={`vori-bounce vori-content-enter ${GROUP_MEASURE}`}
          header={{ info: icon, description, actions }}>
      {children}
    </Page>
  );
}

/** A setting this build can show but not change: the value, and where
 *  it is actually set. Never a dead control. */
export function ReadOnlyRow({ label, value, where }: {
  label: string; value: React.ReactNode; where: string;
}) {
  return (
    <div className={`flex flex-col gap-sm py-sm last:after:hidden md:flex-row md:items-center md:gap-md ${ROW_RULE.below}`}>
      <span className="w-[100px] shrink-0 text-body text-fg md:w-[120px]">{label}</span>
      <span className="min-w-0 flex-1 truncate font-mono text-body text-fg-muted">{value}</span>
      <Tooltip content="read-only in this build">
        <span className="shrink-0 font-mono text-label text-fg-faint">
          {where}
        </span>
      </Tooltip>
    </div>
  );
}

/** The server's known Kokoro voices (vori/session.py _KNOWN_VOICES). There
 *  is no enumeration act yet (audit B: `list_voices`); this constant mirrors
 *  the server list and set_voice validates against the same set. */
export const KNOWN_VOICES = [
  'af_heart', 'af_bella', 'af_nicole', 'af_sarah', 'af_sky',
  'am_adam', 'am_michael', 'bf_emma', 'bf_isabella', 'bm_george', 'bm_lewis',
];
