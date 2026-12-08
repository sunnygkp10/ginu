import { InlineAlert } from '../../components/InlineAlert';
import { PageHeader } from '../../components/Header';
import { Presence } from '../../components/Presence';
/**
 * Finish (onboarding design §10.5, §12.1 item 5) — the last step. Nothing
 * is spoken here or by leaving it (ON-43): the first voice line is
 * `voice_enter`'s, and nothing calls that until "Start conversation" is
 * actually pressed on the home landing.
 *
 * The two buttons are this screen's whole footer (§12.1) — there is no
 * separate Continue: recording the seeding choice (`onboarding_step
 * {step: "finish", state}`) and landing on home are the same action,
 * because there is nothing left to decide once one of the two is picked.
 */

import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Button } from '../../components/Button';
import { NotWiredButton } from '../../components/NotWired';
import { connection } from '../../connection/connection';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useWired } from '../../store/wired';

export function Finish() {
  const navigate = useNavigate();
  const wired = useWired({ acts: ['onboarding_step'] });
  const [pending, setPending] = useState<'done' | 'skipped' | null>(null);
  const [error, setError] = useState('');

  const choose = (state: 'done' | 'skipped') => {
    setPending(state);
    setError('');
    connection.act('onboarding_step', { step: 'finish', state }, (ok, why) => {
      if (ok) {
        navigate('/');
      } else {
        setPending(null);
        setError(why || 'that choice could not be recorded');
      }
    });
  };

  return (
    <div className="flex h-full flex-col items-center justify-center gap-2xl p-lg text-center md:px-2xl">
      <div className="self-end"><InfoIcon surface="onboarding-finish" /></div>
      <div className="flex flex-col items-center gap-sm">
        <span aria-hidden className="font-mono text-title text-fg">◉‿◉</span>
        <PageHeader className="text-center">Ginu is ready in text mode. Press Start conversation to talk.</PageHeader>
      </div>

      <p className="max-w-md text-body text-fg-muted">
        A few voice questions can fill in your profile, or you can skip that and fill it in later from Settings.
      </p>

      <Presence>{error && <InlineAlert tone="error" bare>{error}</InlineAlert>}</Presence>

      <div className="flex flex-wrap justify-center gap-md">
        {wired.wired ? (
          <>
            <Button pending={pending === 'skipped'} variant="secondary" disabled={pending !== null} onClick={() => choose('skipped')}>
              {pending === 'skipped' ? 'skipping…' : "Skip — I'll fill the profile in Settings"}
            </Button>
            <Button pending={pending === 'done'} variant="primary" disabled={pending !== null} onClick={() => choose('done')}>
              {pending === 'done' ? 'continuing…' : 'Ask me a few questions by voice later'}
            </Button>
          </>
        ) : (
          <>
            <NotWiredButton label="Skip — I'll fill the profile in Settings" />
            <NotWiredButton label="Ask me a few questions by voice later" />
          </>
        )}
      </div>
    </div>
  );
}
