import { SectionHeader } from '../../components/Header';
import { PageHeader } from '../../components/Header';
import { Presence } from '../../components/Presence';
/**
 * The agreement gate (onboarding design §2.3). Full-window, no rail, no
 * top bar — the first thing seen. It still carries a small ⓘ in its
 * corner (project rule: every user-facing surface gets one; ON-45),
 * reachable even before anything else on screen has been read.
 *
 * Two doors write the same record (§2.4): on the desktop app, before any
 * session exists, this invokes the shell's `accept_agreement` /
 * `decline_agreement` commands; in a plain browser tab against a
 * terminal-started session there is no shell, so the same buttons send
 * the `onboarding_accept` / `onboarding_decline` acts instead. Both write
 * through the identical shape, so the two paths cannot drift (record.py's
 * own doc comment says so).
 *
 * The agreement text ships in the bundle as `legal/terms.md`, `legal/privacy.md`,
 * `legal/legal.json` — a build-time copy of the version in force of
 * `vori-site/src/legal/{terms,privacy}/` (tokens already resolved, the way
 * the site itself resolves them), not a second hand-written source.
 * `scripts/sync-legal-source.mjs` writes the copy;
 * `scripts/sync-legal-source.mjs --check` (wired into `pnpm lint`) fails the
 * build the moment the copy and the website's version in force disagree, the
 * same discipline `lint-legal.mjs` already applies to `legal.json`'s
 * hashes. Run the sync after editing either source.
 */

import { useEffect, useState } from 'react';
import legalManifest from './legal/legal.json';
import termsRaw from './legal/terms.md?raw';
import privacyRaw from './legal/privacy.md?raw';
import { Button } from '../../components/Button';
import { inDesktopShell, tauriCore } from '../../app/desktop';
import { connection } from '../../connection/connection';
import { InfoIcon } from '../../infopanel/InfoIcon';
import MarkdownView from '../../scratchpad/MarkdownView';
import { EnableToggle } from '../../extensions/shared/EnableToggle';
import { Card } from '../../components/Card';

interface LegalDoc {
  heading: string;
  version: string;
  effectiveDate: string;
  fixtureBanner: string;
  body: string;
}

/** Pulls the fixture banner (if this is one), the front-matter `version`
 *  and effective date, and the leading `# heading` out of a legal Markdown
 *  file, leaving the rest as the body to render. Hand-rolled rather than a
 *  YAML parser: the front matter here is a handful of known keys. The
 *  effective date reads either `effective_date:` (this file's own
 *  convention) or the website source's own `effective:`, whose `null`
 *  means the same thing as the key being absent: not yet in force. */
function parseLegalDoc(raw: string): LegalDoc {
  let rest = raw;
  let fixtureBanner = '';
  const bannerMatch = rest.match(/^\*\*(.+?)\*\*\s*\n+/);
  if (bannerMatch && bannerMatch[1].includes('DEVELOPMENT FIXTURE')) {
    fixtureBanner = bannerMatch[1];
    rest = rest.slice(bannerMatch[0].length);
  }
  let version = '';
  let effectiveDate = '';
  const fmMatch = rest.match(/^---\n([\s\S]*?)\n---\n+/);
  if (fmMatch) {
    version = fmMatch[1].match(/^version:\s*(.+)$/m)?.[1]?.trim() ?? '';
    const effRaw = fmMatch[1].match(/^effective_date:\s*(.+)$/m)?.[1]?.trim()
      ?? fmMatch[1].match(/^effective:\s*(.+)$/m)?.[1]?.trim() ?? '';
    effectiveDate = effRaw === 'null' ? '' : effRaw;
    rest = rest.slice(fmMatch[0].length);
  }
  let heading = '';
  const h1Match = rest.match(/^#\s+(.+)\n+/);
  if (h1Match) {
    heading = h1Match[1].trim();
    rest = rest.slice(h1Match[0].length);
  }
  return { heading, version, effectiveDate, fixtureBanner, body: rest.trim() };
}

/** A named section's body, whether it's an H2 or an H3 (the reporting
 *  disclosure lives one level deeper in the real privacy notice, as a row
 *  under "Hosted activities", than it did in the placeholder fixture).
 *  Absent (empty string) reads as "say nothing extra" rather than breaking
 *  the gate — copy that dropped the heading is still safe to accept
 *  against. */
function extractSection(body: string, heading: string): string {
  // `(?![\s\S])` rather than `$`: with the `m` flag `$` matches end-of-line,
  // not just end-of-string, which silently truncated a multi-paragraph
  // section at its first blank line.
  const re = new RegExp(`^#{2,3}\\s+${heading}\\s*\\n+([\\s\\S]*?)(?=\\n#{2,3}\\s|(?![\\s\\S]))`, 'm');
  return re.exec(body)?.[1]?.trim() ?? '';
}

/** Splits an H2 section — heading AND every H3 underneath it — out of a
 *  document body, so it can be rendered behind its own disclosure instead
 *  of inline. Unlike `extractSection`, this stops only at the next `##`,
 *  never at a child `###`: the privacy notice's "Hosted activities" table
 *  is one H2 with a purpose-and-basis-laden H3 per activity, and the whole
 *  table is the clutter, not just its first row. A heading not found reads
 *  as "nothing to collapse" — the full body renders exactly as before. */
function splitH2Section(body: string, heading: string): { before: string; section: string; after: string } {
  const re = new RegExp(`^##\\s+${heading}\\s*\\n+([\\s\\S]*?)(?=\\n##\\s|(?![\\s\\S]))`, 'm');
  const m = re.exec(body);
  if (!m) return { before: body, section: '', after: '' };
  return {
    before: body.slice(0, m.index).trim(),
    section: m[1].trim(),
    after: body.slice(m.index + m[0].length).trim(),
  };
}

// Exported so Settings › Data's "Read again" (§12.2) shows the exact text
// the gate showed, parsed once rather than a second time.
export const TERMS = parseLegalDoc(termsRaw);
export const PRIVACY = parseLegalDoc(privacyRaw);
export const DISCLOSURE = extractSection(PRIVACY.body, 'Anonymous usage statistics');

interface Legal {
  terms: { version: string; sha256: string };
  privacy: { version: string; sha256: string };
  disclosure_version: string;
}

const LEGAL = legalManifest as Legal;

/** The shell's `first_run_state` shape, trimmed to what the gate reads —
 *  the re-presentation banner (§2.5) and the recorded reporting choice.
 *  Fetched, never assumed: a browser tab has no shell to ask, and the
 *  gate reads as a true first run in that case. */
interface ShellGateHint {
  needs_reaccept: boolean;
  previous_version: string;
  reporting_enabled: boolean;
  /** Whether the gate was ever answered; absent on a shell that predates it. */
  reporting_decided?: boolean;
}

function DocHeader({ doc, title = doc.heading, level = 'h2' }: { doc: LegalDoc; title?: string; level?: 'h2' | 'h3' }) {
  const Heading = level;
  // The version number is internal bookkeeping (legal.json's hash and
  // accept payload still key off `doc.version` exactly as before) — a
  // reader deciding whether to accept doesn't need to see "version 1"
  // to do that. The effective date, once one is set, still says
  // something a reader cares about, so it stays.
  return (
    <>
      <Presence>{doc.fixtureBanner && (
        <p className="text-body font-medium" style={{ color: 'var(--error)' }}>{doc.fixtureBanner}</p>
      )}</Presence>
      <div className="flex flex-wrap items-baseline gap-sm">
        <Heading className="text-subhead font-medium text-fg">{title}</Heading>
        {doc.effectiveDate && (
          <span className="font-mono text-body text-fg-faint">effective {doc.effectiveDate}</span>
        )}
      </div>
    </>
  );
}

function DocContent({ doc, collapseHeading }: { doc: LegalDoc; collapseHeading?: string }) {
  const { before, section, after } = collapseHeading
    ? splitH2Section(doc.body, collapseHeading)
    : { before: doc.body, section: '', after: '' };
  return (
    <>
      <MarkdownView text={before} dense />
      {section && (
        <details className="vori-disclosure mt-sm">
          <summary className="vori-tap-min w-fit cursor-pointer text-body text-fg-muted underline underline-offset-4">
            Show the full activity-by-activity detail
          </summary>
          <div className="pt-sm"><MarkdownView text={section} dense /></div>
        </details>
      )}
      <Presence>{after && <div className="mt-sm"><MarkdownView text={after} dense /></div>}</Presence>
    </>
  );
}

// paper surface (§3.1's data-theme wrapper trick, same as the scratchpad's
// light-mode reading pane): the agreement is a document to review, not app
// chrome, so it gets the Light base instead of a hard-coded colour.
// `dense` roles from MarkdownView (text-label body, text-body/-subhead
// headings), not .doc-prose's larger long-form base — the whole user
// agreement and privacy notice have to read on one screen.
const PAPER = 'overflow-y-auto rounded-md border border-edge bg-raised p-md text-fg';

/** One document in its own heading + scrolling paper box. Settings › Data's
 *  "Read again" still shows the two as separate panels. */
export function DocPanel({ doc, collapseHeading }: { doc: LegalDoc; collapseHeading?: string }) {
  return (
    <div className="flex flex-col gap-sm">
      <DocHeader doc={doc} />
      <div data-theme="light-iris" className={`${PAPER} max-h-64`}>
        <DocContent doc={doc} collapseHeading={collapseHeading} />
      </div>
    </div>
  );
}

/** The gate's agreement: user agreement, a rule, then the privacy notice, in
 *  ONE scroll area. Each document keeps a heading of its own; both are plain
 *  UI labels, so neither carries the product name (the screen above already
 *  does) and the legal text's own `# heading` is not shown here. */
function AgreementPanel() {
  return (
    <div data-theme="light-iris" className={`${PAPER} max-h-[28rem]`}>
      <div className="flex flex-col gap-sm">
        <DocHeader doc={TERMS} title="User agreement" level="h3" />
        <DocContent doc={TERMS} />
      </div>
      <hr className="my-lg border-line" />
      <div className="flex flex-col gap-sm">
        <DocHeader doc={PRIVACY} title="Privacy notice" level="h3" />
        <DocContent doc={PRIVACY} collapseHeading="Hosted activities" />
      </div>
    </div>
  );
}

export function Gate() {
  const shell = inDesktopShell();
  const [hint, setHint] = useState<ShellGateHint | null>(null);
  const [reportingOn, setReportingOn] = useState(true);
  const [checked, setChecked] = useState(false);
  const [pending, setPending] = useState<'accept' | 'decline' | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!shell) return;
    let live = true;
    tauriCore()?.invoke('first_run_state').then((raw) => {
      if (!live) return;
      const s = raw as Partial<ShellGateHint> | undefined;
      if (!s) return;
      setHint({
        needs_reaccept: Boolean(s.needs_reaccept),
        previous_version: s.previous_version ?? '',
        reporting_enabled: s.reporting_enabled ?? false,
        reporting_decided: s.reporting_decided,
      });
      // The switch starts on. A recorded answer overrides that, so a person who
      // turned it off stays off through a change of terms. An older shell does
      // not say whether the gate was ever answered; its hint is then trusted.
      if (typeof s.reporting_enabled === 'boolean'
          && (s.reporting_decided ?? true)) setReportingOn(s.reporting_enabled);
    }).catch(() => { /* an older shell, or no manifest — the plain gate still works */ });
    return () => { live = false; };
  }, [shell]);

  const accept = () => {
    setPending('accept');
    setError('');
    const params = {
      terms_version: LEGAL.terms.version, terms_sha256: LEGAL.terms.sha256,
      privacy_version: LEGAL.privacy.version, privacy_sha256: LEGAL.privacy.sha256,
      reporting_enabled: reportingOn, disclosure_version: LEGAL.disclosure_version,
    };
    if (shell) {
      tauriCore()?.invoke('accept_agreement', params)
        .catch((why) => { setPending(null); setError(String(why)); });
    } else {
      connection.act('onboarding_accept', params, (ok, why) => {
        setPending(null);
        if (!ok) setError(why || 'the agreement could not be accepted');
      });
    }
  };

  const decline = () => {
    setPending('decline');
    setError('');
    if (shell) {
      tauriCore()?.invoke('decline_agreement')
        .catch((why) => { setPending(null); setError(String(why)); });
    } else {
      connection.act('onboarding_decline', {}, (ok, why) => {
        if (!ok) { setPending(null); setError(why || 'the decline could not be recorded'); }
      });
    }
  };

  return (
    <div className="flex h-full flex-col items-center overflow-y-auto p-lg md:px-2xl md:py-3xl">
      <div className="flex w-full max-w-2xl flex-col gap-2xl">
        <div className="self-end"><InfoIcon surface="onboarding-gate" /></div>
        <div className="flex flex-col items-center gap-sm text-center">
          <span aria-hidden className="font-mono text-title text-fg">◉‿◉</span>
          <PageHeader className="text-center">Before Ginu starts, read and accept the agreement.</PageHeader>
          <Presence>{hint?.needs_reaccept && (
            <p className="text-body" style={{ color: 'var(--error)' }}>
              The agreement changed (v{hint.previous_version} → v{TERMS.version}). Read and accept again to continue.
            </p>
          )}</Presence>
        </div>

        <div className="flex flex-col gap-sm">
          <SectionHeader>User agreement and privacy notice</SectionHeader>
          <AgreementPanel />
        </div>

        <Card className="flex flex-col gap-sm">
          <div className="flex items-center justify-between gap-md">
            <label htmlFor="onboarding-reporting" className="text-body font-medium text-fg">
              Send basic usage reports
            </label>
            <EnableToggle enabled={reportingOn} onToggle={setReportingOn} label="basic usage reporting" />
          </div>
          <p className="text-body text-fg-muted">
            On by default: anonymous counts only — a random install id, app version, OS family and
            when a session starts, ends and checks in. Never your files, conversations or commands.
            Turn it off here, or any time in Settings › Data.
          </p>
          {DISCLOSURE && (
            <details className="vori-disclosure">
              <summary className="vori-tap-min w-fit cursor-pointer text-body text-fg-muted underline underline-offset-4">
                What this sends
              </summary>
              <div className="doc-prose pt-sm"><MarkdownView text={DISCLOSURE} /></div>
            </details>
          )}
        </Card>

        <label className="flex items-start gap-md">
          <input
            type="checkbox"
            checked={checked}
            onChange={(e) => setChecked(e.target.checked)}
            className="mt-3xs h-4 w-4 shrink-0" style={{ accentColor: 'var(--listening)' }}
          />
          <span className="text-body text-fg">
            I have read and accept the Ginu user agreement (v{TERMS.version})
          </span>
        </label>

        <Presence>{error && <p role="alert" className="text-body" style={{ color: 'var(--error)' }}>{error}</p>}</Presence>

        <div className="flex flex-wrap justify-end gap-md">
          <Button pending={pending === 'decline'} variant="secondary" disabled={pending !== null} onClick={decline}>
            {pending === 'decline' ? 'declining…' : 'Decline and quit'}
          </Button>
          <Button pending={pending === 'accept'} variant="primary" disabled={!checked || pending !== null} onClick={accept}>
            {pending === 'accept' ? 'accepting…' : 'Accept and continue'}
          </Button>
        </div>
      </div>
    </div>
  );
}
