import { Page } from '../../components/Page';
import { InlineAlert } from '../../components/InlineAlert';
import { SectionHeader } from '../../components/Header';
import { LoadingLine } from '../../components/Loaders';
import { PageHeader } from '../../components/Header';
import { PendingButton } from '../../components/PendingButton';
import { Presence } from '../../components/Presence';
/**
 * Prerequisites (onboarding design §5.1, §5.4, §6, §12.1 item 2): the
 * three rows `prereqs.check()` publishes into `session.onboarding.prereqs`
 * — git, tmux, a driveable CLI — each a fact, not a task: a row missing
 * on this platform at all (`absent_here`) reads "not available here"
 * rather than something the user has failed to install, in its own
 * de-emphasised group below the rows that are actually this machine's to
 * fix — tmux missing on Windows must never read like a requirement sitting
 * unmet beside git and the CLI, which is what one flat list did.
 *
 * *Re-check* re-runs the check and, when git just arrived, retries the
 * vault boot on a thread — installing git with this screen open gives you
 * memory without a restart (ON-11, §5.3). The vault-attention block is a
 * different failure: a corrupt or too-new vault that git being present
 * cannot fix (§5.4) — shown only then, so it never duplicates the git
 * row's own "missing" state.
 *
 * The same act also fires on its own — once the instant this screen opens,
 * again on window focus or the tab becoming visible, and every 5s while
 * something is still missing — because a tool installed after Ginu
 * started is invisible to a naive re-check anyway: `prereqs.check()`
 * rebuilds PATH from the OS's own source of truth first (ON-16), which is
 * what makes polling worth doing at all rather than repeating the same
 * stale answer. The polling stops the moment every row settles. A tester
 * has no reason to notice a quiet Re-check button after running an install
 * command, so it sits right under the rows themselves, primary-weighted,
 * beside a live "checking…" / "checked Ns ago" line rather than a state
 * only visible on hover or after scrolling to the footer.
 *
 * A missing row that isn't `installable` still only offers the copyable
 * hint (mac's `xcode-select`/`brew`, Linux's package command) — `Install`
 * only appears on Windows for git (winget). The CLI row (macprereq) is a
 * card per `cli_discovery` entry instead of one hint: each carries its own
 * Install (Anthropic's installer / npm, Mac and Windows both — never
 * Linux) and Sign in, so a machine with Codex but no Claude reads as
 * "pick whichever you want or already have" rather than naming just one.
 * `onboarding_install` (ON-7 addendum) always takes a card's own id, never
 * the row's, and either action re-checks with no restart needed.
 *
 * *Continue* is disabled while a **required** row (`optional === false`,
 * today only git) is missing — a row that is `absent_here` or `optional`
 * (tmux, a CLI: their absence only turns off a section, never memory)
 * never blocks it. `goContinue` only ever fires once that is true, so the
 * recorded state is `done` unless an optional row is still missing, in
 * which case it is `skipped` — a real answer, not a failure. Because
 * Continue already refuses to move on required-missing, there is no
 * separate "you can continue without X" line beneath it any more — the
 * disabled button and the sentence beside it are the one place that says so.
 *
 * `CopyHintButton` falls back to `document.execCommand('copy')` when the
 * async Clipboard API throws — some Windows webviews refuse it outright —
 * and always shows the true outcome ("copied" / "copy failed") rather than
 * swallowing the rejection, which used to leave whatever was on the
 * clipboard before the click looking like this button's own output.
 */

import { CheckCircle2, CircleAlert, CircleDashed, Copy } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Button } from '../../components/Button';
import { NotWiredButton } from '../../components/NotWired';
import { formatBytes } from '../../app/format';
import { connection } from '../../connection/connection';
import { DownloadLine } from '../../components/DownloadLine';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useSession } from '../../store/slices';
import { useWired } from '../../store/wired';
import { ICON } from '../../components/icons'
import { Card } from '../../components/Card';

type PrereqStatus = 'ok' | 'missing' | 'needs sign-in' | 'not available here';

/** One `clis[]` entry (macprereq) — the "cli" row's only, one card per
 *  `cli_discovery.CLIS` id. Absent entirely on a backend that predates
 *  this (`PrereqRowData.clis` is optional for exactly that reason) —
 *  never assume it is there without checking. */
type CliCardData = {
  id: string; label: string; driveable: boolean; installed: boolean;
  has_login: boolean; auth: string; version: string; reason: string;
  ready: boolean; installable: boolean;
};

type PrereqRowData = {
  id: string; label: string; ok: boolean; version: string;
  required_for: string; hint: string; command: string; absent_here: string;
  optional: boolean; installable: boolean;
  needs_sign_in: boolean; sign_in_target: string;
  /** The "cli" row only, and only on a backend new enough to send it — an
   *  old backend's row simply has no `clis` key at all. */
  clis?: CliCardData[];
};

function statusOf(row: { ok: boolean; absent_here: string; needs_sign_in: boolean }): PrereqStatus {
  if (row.absent_here) return 'not available here';
  if (row.needs_sign_in) return 'needs sign-in';
  return row.ok ? 'ok' : 'missing';
}

type CliCardStatus = 'ready' | 'missing' | 'needs sign-in' | 'unsupported';

/** `!driveable` (no adapter yet — Kiro today) reads as its own state
 *  rather than "missing", since installing it would change nothing Ginu
 *  can do with it yet. A card with no sign-in command of its own is
 *  `ready` the instant it's installed (`prereqs.py::_cli_ready`) — this
 *  mirrors that on the wire rather than re-deriving it from `has_login`. */
function cliCardStatus(card: CliCardData): CliCardStatus {
  if (!card.driveable) return 'unsupported';
  if (!card.installed) return 'missing';
  if (!card.ready) return 'needs sign-in';
  return 'ready';
}

function glyphStatusFor(status: CliCardStatus): PrereqStatus {
  if (status === 'ready') return 'ok';
  if (status === 'unsupported') return 'not available here';
  return status;
}

/** "Install git and sign in to a supported CLI to continue" — one phrase
 *  per blocking row, since git's fix is an install and the CLI's (once
 *  it is already installed) is a sign-in, never the same verb. */
function blockingText(rows: PrereqRowData[]): string {
  const phrases = rows.map((r) => (r.needs_sign_in ? `sign in to ${r.label}` : `install ${r.label}`));
  const joined = phrases.join(' and ');
  return joined.charAt(0).toUpperCase() + joined.slice(1);
}

/** The status glyph beside each row's label — the same three colours the
 *  text status already used (§5.5.1's `text-ok`/`text-error`/`text-fg-faint`
 *  tokens), plus a spinner while this row's own install is running. Every
 *  state carries its own accessible label since the icon, not the prose
 *  beside it, is what a future layout might end up relying on alone. */
function StatusGlyph({ status, installing }: { status: PrereqStatus; installing: boolean }) {
  if (installing) {
    return (
      <span className="vori-spinner text-fg-muted" role="img" aria-label="installing" />
    );
  }
  if (status === 'ok') {
    return <CheckCircle2 size={ICON.inline} strokeWidth={1.75} className="text-ok" role="img" aria-label="installed" />;
  }
  if (status === 'needs sign-in') {
    return <CircleDashed size={ICON.inline} strokeWidth={1.75} className="text-fg-muted" role="img" aria-label="needs sign-in" />;
  }
  if (status === 'not available here') {
    return <CircleDashed size={ICON.inline} strokeWidth={1.75} className="text-fg-faint" role="img" aria-label="not available on this platform" />;
  }
  return <CircleAlert size={ICON.inline} strokeWidth={1.75} className="text-error" role="img" aria-label="missing" />;
}

/** `navigator.clipboard.writeText` refuses outright in some Windows
 *  webviews (no secure context, no permission granted) — a rejection this
 *  file used to swallow silently, leaving whatever was on the clipboard
 *  before the click looking like this button's output. `execCommand`
 *  still works in exactly those contexts, so it is the fallback rather
 *  than a second, different way to fail quietly. */
function legacyCopy(text: string): boolean {
  const el = document.createElement('textarea');
  el.value = text;
  el.style.position = 'fixed';
  el.style.opacity = '0';
  document.body.appendChild(el);
  el.focus();
  el.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  document.body.removeChild(el);
  return ok;
}

function CopyHintButton({ command }: { command: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const copy = async () => {
    let ok = false;
    try {
      await navigator.clipboard.writeText(command);
      ok = true;
    } catch {
      ok = legacyCopy(command);
    }
    setState(ok ? 'copied' : 'failed');
    setTimeout(() => setState('idle'), 1500);
  };
  return (
    <PendingButton
      onClick={copy}
      aria-label="copy the install command"
      className="vori-tap-min inline-flex items-center gap-2xs rounded-sm text-body text-fg-muted transition hover:text-fg"
    >
      <Copy size={ICON.inline} strokeWidth={1.5} aria-hidden="true" />
      {state === 'copied' ? 'copied' : state === 'failed' ? 'copy failed' : 'copy'}
    </PendingButton>
  );
}

/** "checking…" wins outright; otherwise how long ago the last completed
 *  check landed, or '' before the first one has. Kept to whole seconds —
 *  a tester glancing over after running an install command reads "checked
 *  9s ago", not a clock. */
function checkedAgoText(lastCheckedAt: number | null): string {
  if (lastCheckedAt === null) return '';
  const s = Math.max(0, Math.round((Date.now() - lastCheckedAt) / 1000));
  return s < 2 ? 'checked just now' : `checked ${s}s ago`;
}

/** One CLI's own card (macprereq) — its own Install/Sign-in, never a
 *  sibling's. `onInstall`/`onSignIn` always send this card's own id, per
 *  `install_acts.py`'s docstring: a `cli_discovery` id ("claude", "codex",
 *  "gemini"), never the row's ("cli"). */
function CliCard({ card, install, installWired, onInstall, signInWired, signingIn, signInNote, onSignIn }: {
  card: CliCardData;
  install: { id: string; state: string; error: string } | undefined;
  installWired: boolean;
  onInstall: (id: string) => void;
  signInWired: boolean;
  signingIn: string;
  signInNote: string;
  onSignIn: (target: string) => void;
}) {
  const status = cliCardStatus(card);
  const installing = install?.state === 'running' && install.id === card.id;
  const installFailed = install?.state === 'error' && install.id === card.id;
  // One install at a time (install_acts.py's own rule) — every other
  // card's button waits rather than racing a second onboarding_install.
  const anotherInstalling = install?.state === 'running' && install.id !== card.id;
  const signingInHere = signingIn === card.id;
  return (
    <Card className="flex flex-col gap-2xs">
      <div className="flex flex-wrap items-center justify-between gap-sm">
        <span className="inline-flex items-center gap-xs text-body font-medium text-fg">
          <StatusGlyph status={glyphStatusFor(status)} installing={installing} />
          {card.label}
        </span>
        <span className={`font-mono text-body ${status === 'ready' ? 'text-ok' : status === 'missing' ? 'text-error' : status === 'needs sign-in' ? 'text-fg-muted' : 'text-fg-faint'}`}>
          {installing ? 'installing…' : status}{status === 'ready' && card.version && ` · ${card.version}`}
        </span>
      </div>
      {status === 'unsupported' && card.reason && (
        <span className="text-body text-fg-faint">{card.reason}</span>
      )}
      {status === 'missing' && card.installable && (
        installWired
          ? (
            <Button pending={installing} variant="secondary" size="compact"
                    disabled={installing || anotherInstalling}
                    onClick={() => onInstall(card.id)}>
              {installing ? 'installing…' : 'Install'}
            </Button>
          )
          : <NotWiredButton label="Install" />
      )}
      <Presence>{status === 'needs sign-in' && (
        <div className="flex flex-wrap items-center gap-sm">
          <span className="text-body text-fg-muted">not confirmed signed in.</span>
          {signInWired
            ? (
              <Button pending={signingInHere} variant="secondary" size="compact" disabled={signingInHere}
                      onClick={() => onSignIn(card.id)}>
                {signingInHere ? 'opening…' : 'Sign in'}
              </Button>
            )
            : <NotWiredButton label="Sign in" />}
        </div>
      )}</Presence>
      <Presence>{installFailed && (
        <InlineAlert tone="error" bare>{install?.error || 'the install failed'}</InlineAlert>
      )}</Presence>
      <Presence>{status === 'needs sign-in' && signInNote && (
        <p className="text-body text-fg-muted">{signInNote}</p>
      )}</Presence>
    </Card>
  );
}

function PrereqRow({ row, install, installWired, onInstall, signInWired, signingIn, signInNote, signInNoteFor, onSignIn }: {
  row: PrereqRowData;
  install: { id: string; state: string; error: string } | undefined;
  installWired: boolean;
  onInstall: (id: string) => void;
  signInWired: boolean;
  signingIn: string;
  signInNote: string;
  signInNoteFor: string;
  onSignIn: (target: string) => void;
}) {
  const status = statusOf(row);
  const installing = install?.state === 'running' && install.id === row.id;
  const installFailed = install?.state === 'error' && install.id === row.id;
  // One install at a time (install_acts.py's own rule) — every other
  // row's button waits rather than racing a second onboarding_install.
  const anotherInstalling = install?.state === 'running' && install.id !== row.id;
  const signingInHere = signingIn === row.sign_in_target;
  // Present and non-empty only on a backend new enough to send it
  // (macprereq) — an old backend's row has no `clis` key at all, and this
  // falls back to the single hint/command/sign-in layout below exactly as
  // it always has.
  const cliCards = row.clis && row.clis.length > 0 ? row.clis : undefined;
  return (
    <Card className="flex flex-col gap-xs">
      <div className="flex flex-wrap items-center justify-between gap-sm">
        <span className="inline-flex items-center gap-xs text-body font-medium text-fg">
          <StatusGlyph status={status} installing={installing} />
          {row.label}
        </span>
        <span className={`font-mono text-body ${status === 'ok' ? 'text-ok' : status === 'missing' ? 'text-error' : status === 'needs sign-in' ? 'text-fg-muted' : 'text-fg-faint'}`}>
          {installing ? 'installing…' : status}{status === 'ok' && row.version && ` · ${row.version}`}
        </span>
      </div>
      <span className="text-body text-fg-muted">needed for {row.required_for}</span>
      {cliCards ? (
        <div className="flex flex-col gap-sm">
          <span className="text-body text-fg-muted">Pick whichever CLI you want or already have.</span>
          {cliCards.map((card) => (
            <CliCard key={card.id} card={card} install={install}
                     installWired={installWired} onInstall={onInstall}
                     signInWired={signInWired} signingIn={signingIn}
                     signInNote={signInNoteFor === card.id ? signInNote : ''}
                     onSignIn={onSignIn} />
          ))}
        </div>
      ) : (
        <>
          <Presence>{status === 'missing' && row.hint && (
            <div className="flex flex-wrap items-center gap-sm">
              <span className="text-body text-fg-muted">{row.hint}</span>
              {row.command && <CopyHintButton command={row.command} />}
              {row.installable && (
                installWired
                  ? (
                    <Button pending={installing} variant="secondary" size="compact"
                            disabled={installing || anotherInstalling}
                            onClick={() => onInstall(row.id)}>
                      {installing ? 'installing…' : 'Install'}
                    </Button>
                  )
                  : <NotWiredButton label="Install" />
              )}
            </div>
          )}</Presence>
          <Presence>{status === 'needs sign-in' && (
            <div className="flex flex-wrap items-center gap-sm">
              <span className="text-body text-fg-muted">{row.version} is installed but not signed in.</span>
              {signInWired
                ? (
                  <Button pending={signingInHere} variant="secondary" size="compact" disabled={signingInHere}
                          onClick={() => onSignIn(row.sign_in_target)}>
                    {signingInHere ? 'opening…' : 'Sign in'}
                  </Button>
                )
                : <NotWiredButton label="Sign in" />}
            </div>
          )}</Presence>
          <Presence>{installFailed && (
            <InlineAlert tone="error" bare>{install?.error || 'the install failed'}</InlineAlert>
          )}</Presence>
          <Presence>{status === 'needs sign-in' && signInNote && (
            <p className="text-body text-fg-muted">{signInNote}</p>
          )}</Presence>
        </>
      )}
    </Card>
  );
}

export function Prereqs() {
  const onboarding = useSession((s) => s.data.onboarding);
  const vault = useSession((s) => s.data.vault);
  const weights = useSession((s) => s.data.weights);
  const recheckWired = useWired({ acts: ['onboarding_recheck'] });
  const stepWired = useWired({ acts: ['onboarding_step'] });
  const installWired = useWired({ acts: ['onboarding_install'] });
  const signInWired = useWired({ acts: ['cli_login'] });
  const [continuing, setContinuing] = useState(false);
  const [continueError, setContinueError] = useState('');
  const [checking, setChecking] = useState(false);
  const [lastCheckedAt, setLastCheckedAt] = useState<number | null>(null);
  const [, forceTick] = useState(0);
  const [signingIn, setSigningIn] = useState('');
  const [signInNote, setSignInNote] = useState('');
  // Which id (a card's, or the old row's) `signInNote` answered — a note
  // outlives `signingIn` (cleared back to '' the moment the act replies),
  // so without this a second CLI card's note would show up beside the
  // first one's Sign in button instead of its own.
  const [signInNoteFor, setSignInNoteFor] = useState('');

  const rows: PrereqRowData[] = onboarding?.prereqs ?? [];
  // The gate publishes `step: 'prereqs'` before the check itself has run
  // (session.py's own seed carries an empty `prereqs` list) — an empty
  // array here means "not checked yet", never "nothing is required".
  // Read literally, `requiredOk` would otherwise be vacuously true on that
  // first render and let Continue through before anything was verified.
  const prereqsLoaded = rows.length > 0;
  // `absent_here` is a fact about the platform, not a task for this one —
  // grouped and de-emphasised below the rows that are actually this
  // machine's to fix, so tmux missing on Windows never reads like a
  // requirement sitting unmet beside git and the CLI.
  const activeRows = rows.filter((r) => !r.absent_here);
  const absentRows = rows.filter((r) => r.absent_here);
  const install = onboarding?.install;
  const gitOk = rows.find((r) => r.id === 'git')?.ok ?? true;
  // §5.4's block is for a vault that git cannot fix (corrupt, too new) —
  // shown only once the git row itself is not the explanation, so the two
  // never say the same thing twice.
  const showVaultAttention = gitOk && vault?.status === 'unavailable' && Boolean(vault.error);

  const missingRows = rows.filter((r) => !r.ok && !r.absent_here);
  const allSettled = prereqsLoaded && missingRows.length === 0;
  // Only a non-optional row may hold Continue back — tmux is the one
  // truly optional row (missing turns off a section, never memory or the
  // ability to talk to Ginu at all). git and a signed-in CLI both block.
  const blockingRows = missingRows.filter((r) => !r.optional);
  const requiredOk = prereqsLoaded && blockingRows.length === 0;

  const runInstall = (id: string) => {
    if (!installWired.wired) return;
    connection.act('onboarding_install', { id }, () => {});
  };

  const runSignIn = (target: string) => {
    if (!signInWired.wired || !target) return;
    setSigningIn(target);
    setSignInNote('');
    connection.act('cli_login', { platform: target }, (ok, why) => {
      setSigningIn('');
      setSignInNoteFor(target);
      setSignInNote(why || (ok ? 'sign-in opened' : 'could not open sign-in'));
    });
  };

  // `manual` only from the button: a press also lifts any "no" given to a
  // just-in-time install (capability_ask.py); the poll never does.
  const recheck = (manual = false) => {
    if (!recheckWired.wired) return;
    setChecking(true);
    connection.act('onboarding_recheck', manual ? { manual: true } : {}, () => {
      setChecking(false);
      setLastCheckedAt(Date.now());
    });
  };

  // A tester who just ran an install command has no reason to know a
  // Re-check button exists — the fresh state has to find them instead.
  // Checked once the instant the screen opens (making "checked fresh every
  // time this screen opens" above literally true, not just true at the
  // last app boot), then live-ticked so "checked Ns ago" counts up beside
  // it rather than sitting still.
  useEffect(() => {
    recheck();
    const tick = window.setInterval(() => forceTick((n) => n + 1), 1000);
    return () => window.clearInterval(tick);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per mount only; recheck re-reads recheckWired.wired itself
  }, []);

  // ON-16: a tool installed while this screen is open (this process's PATH
  // was inherited at spawn, so it cannot see it on its own) must show up
  // without a hand-pressed Re-check — poll gently while the screen has
  // focus, and on regaining it, stopping the moment nothing required is
  // still missing.
  useEffect(() => {
    if (!recheckWired.wired || allSettled) return;
    const onFocusOrVisible = () => {
      if (document.visibilityState === 'hidden') return;
      recheck();
    };
    window.addEventListener('focus', onFocusOrVisible);
    document.addEventListener('visibilitychange', onFocusOrVisible);
    const id = window.setInterval(() => recheck(), 5000);
    return () => {
      window.removeEventListener('focus', onFocusOrVisible);
      document.removeEventListener('visibilitychange', onFocusOrVisible);
      window.clearInterval(id);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- recheck closes over stable setters/connection.act; only wired/allSettled should restart the poll
  }, [recheckWired.wired, allSettled]);

  const goContinue = () => {
    // A required row missing is never a reason `onboarding_step` sees —
    // the button beneath this is disabled for exactly that case, and this
    // guard is the same rule holding for anything that still calls in
    // (a stale ref, a test) rather than the browser's own click.
    if (!requiredOk) return;
    setContinuing(true);
    setContinueError('');
    connection.act(
      'onboarding_step',
      { step: 'prereqs', state: allSettled ? 'done' : 'skipped' },
      (ok, why) => {
        setContinuing(false);
        if (!ok) setContinueError(why || 'could not continue');
      },
    );
  };

  return (
    <Page gap="loose" natural>
      <PageHeader info={<InfoIcon surface="onboarding-prereqs" />} description="What Ginu needs on this machine, checked fresh every time this screen opens.">Prerequisites</PageHeader>

      <div className="flex flex-col gap-md">
        <Presence>{!prereqsLoaded && (
          <Card >
            <LoadingLine>Checking this machine…</LoadingLine>
          </Card>
        )}</Presence>
        {activeRows.map((row) => (
          <PrereqRow key={row.id} row={row} install={install}
                     installWired={installWired.wired} onInstall={runInstall}
                     signInWired={signInWired.wired} signingIn={signingIn}
                     signInNote={signInNote} signInNoteFor={signInNoteFor}
                     onSignIn={runSignIn} />
        ))}
      </div>

      <Presence>{absentRows.length > 0 && (
        <div className="flex flex-col gap-xs">
          <SectionHeader variant="eyebrow">Not on this platform</SectionHeader>
          {absentRows.map((row) => (
            <div key={row.id} className="flex flex-wrap items-baseline gap-xs text-body text-fg-faint">
              <span className="font-medium">{row.label}</span>
              <span>— {row.absent_here}</span>
            </div>
          ))}
        </div>
      )}</Presence>

      {/* Right where the eye lands after running an install command — not
          buried below beside Continue, where the tester never saw it.
          The button keeps its own label and size whether or not a check is
          running — mounted throughout, never swapped for a different node —
          so an automatic poll (every 5s while something's missing) reads as
          "the spinner blinked" rather than "the button vanished and came
          back", which is what changing its text used to do. */}
      <div className="flex flex-wrap items-center gap-md">
        {recheckWired.wired
          ? (
            <Button pending={checking} variant="primary" disabled={checking} onClick={() => recheck(true)}
                    className="inline-flex items-center gap-xs">
              <span aria-hidden="true"
                    className={`vori-spinner transition-opacity duration-micro ${checking ? 'opacity-100' : 'opacity-0'}`} />
              Re-check
            </Button>
          )
          : <NotWiredButton label="Re-check" />}
        <span role="status" aria-live="polite" className="text-body text-fg-muted">
          {checking ? 'Checking…' : checkedAgoText(lastCheckedAt)}
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-md">
        {stepWired.wired
          ? <Button variant="primary" disabled={continuing || !requiredOk} onClick={goContinue}>{continuing ? 'continuing…' : 'Continue'}</Button>
          : <NotWiredButton label="Continue" />}
        {!requiredOk && (
          <InlineAlert tone="error" bare role="status">{blockingText(blockingRows)} to continue</InlineAlert>
        )}
      </div>

      <Presence>{continueError && <InlineAlert tone="error" bare>{continueError}</InlineAlert>}</Presence>

      <Presence>{showVaultAttention && (
        <div className="flex flex-col gap-xs rounded-md border border-error p-md">
          <h2 className="text-subhead font-medium text-fg">Your vault needs attention</h2>
          <p className="text-body text-fg-muted">{vault.error}</p>
        </div>
      )}</Presence>

      {weights?.stage === 'downloading' || weights?.stage === 'error' ? (
        <DownloadLine />
      ) : weights?.total_bytes ? (
        <p className="font-mono text-body text-fg-faint">
          Ginu will download about {formatBytes(weights.total_bytes)} of speech models on first run.
        </p>
      ) : null}
    </Page>
  );
}
