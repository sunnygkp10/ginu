import { pendingAct } from '../../components/pendingAction';
/**
 * `/settings/updates` — the detail surface behind the top-bar chip
 * (updates-and-distribution §4.2, §2.5).
 *
 * The chip says one thing; everything else is here: what you are running,
 * what exists, when it was published, what changed, the one switch, and
 * the three deliberate actions — check, consent to fetch, wave it away.
 *
 * Three rules this screen is written to keep:
 *
 * - **A refusal is a sentence, in place.** A manual check that fails puts
 *   one line beside the button. Never a modal, never a toast, and never
 *   spoken — `check_error` is set only by a check somebody pressed for
 *   (§2.5); a background check that fails leaves no trace at all.
 * - **Nothing here downloads anything on its own.** `update_fetch` is the
 *   consent boundary and it lives on the server; this screen asks, and
 *   what comes back is either a version to hand the shell or a refusal to
 *   show. No answer is not consent, and no timer turns it into one.
 * - **`stage` is the verb.** idle → offer to install, fetching → say so,
 *   ready → offer the restart that makes it take, failed → the reason.
 *   One reading, four branches, nothing invented in between.
 */

import { useEffect, useRef, useState } from 'react';
import { connection } from '../../connection/connection';
import { EnableToggle } from '../../extensions/shared/EnableToggle';
import { Button } from '../../components/Button';
import { NotWired } from '../../components/NotWired';
import { Tooltip } from '../../components/Tooltip';
import { InfoIcon } from '../../infopanel/InfoIcon';
import MarkdownView from '../../scratchpad/MarkdownView';
import { stripHtmlComments } from '../../tours/whatsNew';
import { useUpdates } from '../../store/slices';
import { useWired } from '../../store/wired';
import {
  UPDATE_FETCH, UPDATE_RESTART, inDesktopShell, tauriEvent, useShellVersion,
} from '../../app/desktop';
import { GroupPage, Section } from './shared';
import { WhatsNewButton } from '../../tours/EntryPoints';
import { compareVersions } from '../../tours/whatsNew';
import { ROW_RULE } from '../../components/Divider';

/** The one sentence a failed manual check gets (§2.5). Fixed wording: the
 *  reason underneath varies (DNS, TLS, a 502, a manifest this build does
 *  not understand) and none of it is the reader's problem. */
const CHECK_FAILED = "couldn't reach the update service";

/** A newer release exists but its manifest has no artefact for this
 *  platform (Linux today). `evaluate()` in vori/updates/check.py reports
 *  that as a successful check with `available` false — not an error — so
 *  "nothing newer" would be a lie here; it is told apart by `latest`. */
const NO_PLATFORM = "Updates for this platform aren't published yet";

function ago(iso: string | null): string {
  if (!iso) return 'never';
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return iso;
  const mins = Math.floor((Date.now() - t) / 60000);
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

function pubDate(iso: string): string {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return iso;
  return new Date(t).toLocaleDateString(undefined,
    { year: 'numeric', month: 'short', day: 'numeric' });
}

function megabytes(bytes: number): string {
  if (!bytes) return '';
  return `${Math.round(bytes / 1_000_000)} MB`;
}

/** label · value, the grammar the other groups' read-only rows already
 *  use. Not `ReadOnlyRow` — that one carries a "read-only in this build"
 *  tooltip, and these values are not settings anybody could change. */
function Fact({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className={`flex flex-col gap-2xs py-sm last:after:hidden md:flex-row md:items-center md:gap-md ${ROW_RULE.below}`}>
      <span className="w-[100px] shrink-0 text-body text-fg md:w-[120px]">{label}</span>
      <span className="min-w-0 flex-1 font-mono text-body text-fg-muted">{value}</span>
    </div>
  );
}

export function UpdatesGroup() {
  const u = useUpdates((s) => s.data);
  const version = useUpdates((s) => s.version);
  const shellVersion = useShellVersion();
  const wired = useWired({ slices: ['updates'], acts: ['update_check'] });

  // The ack's own words, for the three acts that can refuse. Held here
  // rather than raised as a toast: a refusal about this screen belongs on
  // this screen, where the control that earned it still is.
  const [said, setSaid] = useState('');
  const [checking, setChecking] = useState(false);
  const [restarting, setRestarting] = useState(false);
  // The verdict of a check pressed on this visit. Lives until the next
  // press — never a flash — and is not shown for a slice nobody asked for.
  const [verdict, setVerdict] = useState(false);
  const [nothingNew, setNothingNew] = useState(false);
  const checkingRef = useRef(false);

  // A check that resolves clears whatever the last one said — the slice
  // moving IS the answer, and a stale sentence beside a fresh result is
  // the confusion this screen exists to avoid.
  useEffect(() => {
    if (checkingRef.current) { checkingRef.current = false; setVerdict(true); }
    setChecking(false); setSaid('');
  }, [version]);

  if (!wired.ready) return <GroupPage><NotWired what="Updates" /></GroupPage>;
  if (!wired.wired) {
    return (
      <GroupPage icon={<InfoIcon surface="updates" />}>
        <NotWired what="Updates" />
      </GroupPage>
    );
  }

  const shell = inDesktopShell();
  const offered = u.available && u.latest !== '';
  const unpublished = !offered && u.latest !== '' && u.current !== ''
    && compareVersions(u.latest, u.current) > 0;

  const check = () => {
    setSaid('');
    setVerdict(false);
    setChecking(true);
    checkingRef.current = true;
    connection.act('update_check', {}, (ok, why) => {
      if (!ok) { checkingRef.current = false; setChecking(false); setSaid(why); }
    });
  };

  // Consent. The version acted on is the one the SERVER agreed to, read
  // back off the ack — not the one this page happens to be rendering,
  // which may be a check old by the time the click lands.
  const install = () => {
    setSaid(''); return pendingAct('update_fetch', { version: u.latest }, (ok, why, data) => {
      if (!ok) { setSaid(why); return; }
      const agreed = (data as { version?: string } | null)?.version;
      const ev = tauriEvent();
      if (!ev || !agreed) {
        setSaid('downloading an update needs the Ginu app, not a browser tab');
        return;
      }
      ev.emit(UPDATE_FETCH, { version: agreed });
    });
  };

  const restart = () => {
    const ev = tauriEvent();
    if (!ev) { setSaid('restarting needs the Ginu app, not a browser tab'); return; }
    setRestarting(true);
    ev.emit(UPDATE_RESTART, {});
  };

  const dismiss = () => {
    setSaid(''); return pendingAct('update_dismiss', { version: u.latest }, (ok, why) => {
      if (!ok) setSaid(why);
    });
  };

  const setAuto = (on: boolean) => {
    setSaid('');
    connection.act('update_set_auto', { on }, (ok, why) => {
      if (!ok) setSaid(why);
    });
  };

  return (
    <GroupPage icon={<InfoIcon surface="updates" />} description="The version you are running, and whether a newer one is ready.">
      <Section title="version">
        <Fact label="running" value={shellVersion || u.current || '—'} />
        {shellVersion && u.current && u.current !== shellVersion && (
          <Fact label="session" value={`${u.current} — a session attached from a terminal reports its own version`} />
        )}
        {offered && (
          <Fact
            label="available"
            value={
              <>
                {u.latest}
                {u.pub_date && <span className="text-fg-faint"> · {pubDate(u.pub_date)}</span>}
                {u.size > 0 && <span className="text-fg-faint"> · {megabytes(u.size)}</span>}
              </>
            }
          />
        )}
        {!offered && u.checked_at && (
          <Fact label="available" value={<span className="text-fg-faint">nothing newer</span>} />
        )}
        <Fact label="last checked" value={ago(u.checked_at)} />
        <Fact label="bundle" value={<span className="text-fg-faint">{__VORI_WEB_BUILD__ || 'dev'}</span>} />
        <WhatsNewButton onNothing={setNothingNew} />
        {nothingNew && (
          <span className="text-body text-fg-muted" role="status">Nothing new since you last looked</span>
        )}
      </Section>

      <Section title="check">
        <div className="flex flex-wrap items-center gap-md">
          <Button pending={checking} onClick={check} disabled={checking}>
            {checking ? 'Checking…' : 'Check now'}
          </Button>
          {/* One line, in place. The fixed sentence is what a reader
              needs; the service's own words are the diagnostic, kept
              where a bug report can reach them without crowding the
              screen. */}
          {u.check_error ? (
            <Tooltip content={u.check_error}>
              <span className="min-w-0 truncate text-body text-fg-faint">{CHECK_FAILED}</span>
            </Tooltip>
          ) : verdict && !checking && (
            <span className="flex min-w-0 items-center gap-2xs text-body text-fg-muted" role="status">
              {offered ? `${u.latest} is available` : unpublished ? NO_PLATFORM : (
                <>
                  <span aria-hidden className="text-ok">✓</span>
                  You're on the latest version ({u.current})
                </>
              )}
            </span>
          )}
          {said && <span className="min-w-0 text-body text-fg-faint">{said}</span>}
        </div>
      </Section>

      <Section title="automatic updates">
        <div className="flex items-start gap-md py-2xs">
          <EnableToggle
            enabled={u.auto_update}
            onToggle={setAuto}
            label="install updates automatically"
          />
          <span className="min-w-0 flex-1 text-body text-fg-muted">
            {u.auto_update
              ? 'Updates are downloaded in the background and installed the next time Ginu restarts. You are told afterwards, not asked.'
              : 'Ginu asks before downloading anything. Leaving the question alone is a no.'}
          </span>
        </div>
      </Section>

      {(offered || (nothingNew && u.notes)) && (
        <Section title={`what's new in ${u.latest}`}>
          {u.notes
            ? <MarkdownView text={stripHtmlComments(u.notes)} />
            : <span className="text-body text-fg-faint">no release notes were published for this version</span>}
        </Section>
      )}

      {offered && (
        <Section title="install">
          <div className="flex flex-wrap items-center gap-md py-2xs">
            <Button variant="primary" pending={restarting || u.stage === 'fetching'}
              onClick={u.stage === 'ready' ? restart : install} disabled={!shell}>
              {u.stage === 'ready' ? 'Restart now' : 'Install now'}
            </Button>
            {u.stage === 'ready' && <span className="min-w-0 text-body text-fg-muted">
              {u.latest} is downloaded and installs when you restart Ginu.
            </span>}
            {u.stage === 'fetching' && <span className="text-body text-fg-muted">downloading {u.latest}…</span>}
            {u.stage === 'failed' && u.stage_error && <span className="min-w-0 text-body text-fg-faint">{u.stage_error}</span>}
            {!shell && (
              <span className="min-w-0 text-body text-fg-faint">
                installing needs the Ginu app, not a browser tab
              </span>
            )}
          </div>
          {u.min_os && (
            <span className="text-body text-fg-faint">requires macOS {u.min_os} or newer</span>
          )}
        </Section>
      )}

      {offered && u.latest !== u.dismissed && (
        <Section title="dismiss">
          <div className="flex flex-wrap items-center gap-md py-2xs">
            <Button onClick={dismiss}>Dismiss this version</Button>
            <span className="min-w-0 text-body text-fg-muted">
              Hides the chip for {u.latest} only. The next version raises it again.
            </span>
          </div>
        </Section>
      )}
    </GroupPage>
  );
}
