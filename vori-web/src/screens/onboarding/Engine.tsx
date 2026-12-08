import { Page } from '../../components/Page';
import { InlineAlert } from '../../components/InlineAlert';
import { PageHeader } from '../../components/Header';
import { Presence } from '../../components/Presence';
/**
 * Onboarding's engine step (design §8.2, §12.1 item 3) — not the settings
 * screen of the same name. Lists every row `cli_discovery` knows about
 * and offers "Talk through" over the driveable ones only: capability,
 * never a hard-coded exclusion (ON-14, working copy) — the day a second
 * bridge lands, its row's `driveable` flips with no change here.
 *
 * Continue is always enabled — nothing installed yet is a real state Ginu
 * boots in (text mode), not a reason to trap the first run here. The
 * recorded state is done when an engine is picked, skipped otherwise.
 */

import { ArrowUpRight, Check, RefreshCw } from 'lucide-react';
import { useState } from 'react';
import { Button } from '../../components/Button';
import { NotWiredButton } from '../../components/NotWired';
import { connection } from '../../connection/connection';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useSession } from '../../store/slices';
import { useWired } from '../../store/wired';
import { ICON } from '../../components/icons'
import { Card } from '../../components/Card';

interface CliRow {
  id: string;
  label: string;
  installed: boolean | null;
  auth: string;
  version: string;
  login: string;
  driveable: boolean;
  reason: string;
}

function asCliRow(raw: Record<string, unknown>): CliRow {
  return {
    id: String(raw.id ?? ''),
    label: String(raw.label ?? raw.id ?? ''),
    installed: typeof raw.installed === 'boolean' ? raw.installed : null,
    auth: String(raw.auth ?? 'unknown'),
    version: String(raw.version ?? ''),
    login: String(raw.login ?? ''),
    driveable: Boolean(raw.driveable),
    reason: String(raw.reason ?? ''),
  };
}

export function Engine() {
  const onboarding = useSession((s) => s.data.onboarding);
  const engineWired = useWired({ acts: ['onboarding_engine'] });
  const statusWired = useWired({ acts: ['refresh_engine_status'] });
  const loginWired = useWired({ acts: ['cli_login'] });
  const stepWired = useWired({ acts: ['onboarding_step'] });
  const [note, setNote] = useState('');
  const [loggingIn, setLoggingIn] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [continuing, setContinuing] = useState(false);
  const [continueError, setContinueError] = useState('');

  const rows = (onboarding?.clis ?? []).map(asCliRow);
  const selected = onboarding?.engine ?? '';

  const choose = (id: string) => {
    setNote('');
    connection.act('onboarding_engine', { platform: id }, (ok, why) => {
      if (!ok) setNote(why || `could not choose ${id}`);
    });
  };

  const recheck = () => {
    setChecking(true);
    connection.act('refresh_engine_status', {}, () => setChecking(false));
  };

  const goContinue = () => {
    setContinuing(true);
    setContinueError('');
    connection.act(
      'onboarding_step',
      { step: 'engine', state: selected ? 'done' : 'skipped' },
      (ok, why) => {
        setContinuing(false);
        if (!ok) setContinueError(why || 'could not continue');
      },
    );
  };

  return (
    <Page gap="loose" natural>
      <PageHeader info={<InfoIcon surface="onboarding-engine" />} description="Which CLI Ginu talks through.">Engine</PageHeader>

      <fieldset className="flex flex-col gap-md" role="radiogroup" aria-label="Talk through">
        {rows.map((row) => {
          const signedIn = row.installed === true && row.auth === 'authenticated';
          const signedOut = row.installed === true && row.auth === 'unauthenticated';
          return (
            <Card key={row.id} className="flex flex-col gap-xs">
              <div className="flex flex-wrap items-center justify-between gap-sm">
                <label className="flex items-center gap-md">
                  {row.driveable ? (
                    <input
                      type="radio"
                      name="onboarding-engine"
                      checked={selected === row.id}
                      disabled={!engineWired.wired}
                      onChange={() => choose(row.id)}
                      className="h-4 w-4" style={{ accentColor: 'var(--listening)' }}
                    />
                  ) : (
                    <span className="inline-block h-4 w-4 rounded-pill border border-edge" aria-hidden="true" />
                  )}
                  <span className="text-body font-medium text-fg">{row.label}</span>
                </label>
                <span className={`font-mono text-body ${row.driveable ? 'text-fg-muted' : 'text-fg-faint'}`}>
                  {row.driveable
                    ? (signedIn ? 'signed in' : signedOut ? 'sign in required' : row.installed === false ? 'not installed' : 'status unknown')
                    : 'detected — not yet supported'}
                </span>
              </div>
              {!row.driveable && row.reason && (
                <span className="text-body text-fg-faint">{row.reason}</span>
              )}
              {row.version && <span className="font-mono text-body text-fg-faint">{row.version}</span>}
              {row.driveable && signedOut && row.login && loginWired.wired && (
                <button
                  disabled={loggingIn === row.id}
                  onClick={() => {
                    setLoggingIn(row.id);
                    connection.act('cli_login', { platform: row.id }, (_ok, why) => {
                      setLoggingIn(null);
                      setNote(why || 'sign-in opened in a new shell');
                    });
                  }}
                  className="flex items-center gap-2xs self-start text-body text-error"
                >
                  {loggingIn === row.id ? 'opening…' : 'sign in'}
                  <ArrowUpRight size={ICON.inline} aria-hidden="true" />
                </button>
              )}
              {row.driveable && signedIn && <Check size={ICON.inline} className="text-ok" aria-hidden="true" />}
            </Card>
          );
        })}
      </fieldset>

      <Presence>{note && <p role="status" className="text-body text-fg-muted">{note}</p>}</Presence>

      <div className="flex flex-wrap items-center gap-md">
        {statusWired.wired
          ? <Button pending={checking} variant="secondary" disabled={checking} onClick={recheck}>
              <RefreshCw size={ICON.inline} aria-hidden="true" />{checking ? 'Checking…' : 'Re-check'}
            </Button>
          : <NotWiredButton label="Re-check" />}
        {stepWired.wired
          ? <Button variant="primary" disabled={continuing} onClick={goContinue}>{continuing ? 'continuing…' : 'Continue'}</Button>
          : <NotWiredButton label="Continue" />}
      </div>

      <Presence>{rows.every((r) => !r.driveable) && (
        <p className="text-body text-fg-muted">
          No supported CLI found yet — install one above, then Re-check. Ginu still boots in text mode; you can Continue and pick a CLI later from Settings.
        </p>
      )}</Presence>

      <Presence>{continueError && <InlineAlert tone="error" bare>{continueError}</InlineAlert>}</Presence>
    </Page>
  );
}
