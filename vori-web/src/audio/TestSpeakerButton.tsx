/**
 * "Play test sound" (device-picker plan §3.10, task D5). The Mac plays the
 * tone through the output stream it already has open — never the browser,
 * which would test the wrong speaker — so all this does is ask and wait.
 *
 * Hides itself where the platform cannot choose devices. Disabled, with the
 * reason as its tooltip, while a switch is running, while a phone holds the
 * audio, in text mode, or when the server does not serve the act.
 */

import { InlineAlert } from '../components/InlineAlert';
import { Volume2 } from 'lucide-react';
import { Button } from '../components/Button';
import { useEffect, useRef, useState } from 'react';
import { Presence } from '../components/Presence';
import { useWired } from '../store/wired';
import { useAudioChoice } from './useAudioChoice';
import { sendProvisionalAct } from './types';
import { ICON } from '../components/icons'

/** The server's tone is fixed at about this long (config.TEST_SOUND_S, C8). */
export const TEST_SOUND_S = 0.8;
/** How long the button reads "Playing…": the tone plus half a second for the
 *  ack and the device's own latency. Client-side only — the server returns at
 *  once and has no "finished" event to wait for. */
export const PLAYING_MS = Math.round((TEST_SOUND_S + 0.5) * 1000);

export function TestSpeakerButton() {
  const { choice, supported, switching, blocked, audioHome } = useAudioChoice();
  const wired = useWired({ acts: ['test_speaker'] }).wired;
  const [asking, setAsking] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [refusal, setRefusal] = useState('');
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const live = useRef(true);
  useEffect(() => () => { live.current = false; clearTimeout(timer.current); }, []);

  if (!supported) return null;

  const why = !wired ? 'Not available on this server.'
    : !choice ? 'Not reported by this server.'
    : audioHome === 'remote' ? 'Audio is on your phone right now.'
    : switching ? 'Switching…'
    : blocked ?? '';
  const busy = asking || playing;

  const press = () => {
    if (busy || why) return;
    setRefusal('');
    setAsking(true);
    sendProvisionalAct('test_speaker', {}, (ok, reason) => {
      if (!live.current) return;
      setAsking(false);
      if (!ok) { setRefusal(reason || 'Could not play the test sound.'); return; }
      setPlaying(true);
      timer.current = setTimeout(() => setPlaying(false), PLAYING_MS);
    });
  };

  return <div className="space-y-sm">
    <Button size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" disabled={Boolean(why)} title={why || undefined}
      pending={busy} liveWhilePending onClick={press}>
      <Volume2 size={ICON.inline} aria-hidden="true" />{busy ? 'Playing…' : 'Play test sound'}
    </Button>
    <Presence>{refusal && <InlineAlert tone="error" bare>{refusal}</InlineAlert>}</Presence>
  </div>;
}
