/**
 * The one reader of `machine.audio_choice` (device-picker plan §D1): the
 * slice, whether the act is wired, the switching flag, and `pick`. The quick
 * picker, the Devices tab, the meter and the test button all read through
 * here so none of them re-derives what "switching" or "supported" means.
 *
 * Absent slice (an older backend) is a normal state, not an error: `choice`
 * is undefined and every flag reads as the quiet default.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { useMachine } from '../store/slices';
import { useWired } from '../store/wired';
import { sendProvisionalAct, type AudioKind, type MachineAudioChoice } from './types';

/** The client-side cap on "Switching…" (plan §3.7): the slice clears the
 *  flag, but a server that dies mid-switch must not leave rows locked. Same
 *  number as the server's DEVICE_SWITCH_DEADLINE_S. */
export const SWITCH_CAP_MS = 20_000;

export interface AudioChoiceView {
  /** the slice, or undefined when this server does not report it */
  choice: MachineAudioChoice | undefined;
  /** false on a platform that cannot choose — surfaces hide themselves */
  supported: boolean;
  /** `set_audio_device` is served here */
  wired: boolean;
  /** the server is mid-switch (capped at SWITCH_CAP_MS client-side) */
  switching: boolean;
  /** an ack for a pick is outstanding */
  asking: boolean;
  blocked: string | null;
  audioHome: 'local' | 'remote';
  /** the last refusal's sentence, until the next pick or `dismiss` */
  refusal: string;
  pick: (kind: AudioKind, id: string | null) => void;
  dismiss: () => void;
}

export function useAudioChoice(): AudioChoiceView {
  const choice = useMachine((s) => (s.data as { audio_choice?: MachineAudioChoice }).audio_choice);
  const { wired } = useWired({ acts: ['set_audio_device'] });
  const serverSwitching = choice?.switching === true;

  const [capped, setCapped] = useState(false);
  useEffect(() => {
    if (!serverSwitching) { setCapped(false); return; }
    const t = setTimeout(() => setCapped(true), SWITCH_CAP_MS);
    return () => clearTimeout(t);
  }, [serverSwitching]);

  const [asking, setAsking] = useState(false);
  const [refusal, setRefusal] = useState('');
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);

  const pick = useCallback((kind: AudioKind, id: string | null) => {
    setRefusal('');
    setAsking(true);
    sendProvisionalAct('set_audio_device', { kind, id }, (ok, why) => {
      if (!live.current) return;
      setAsking(false);
      if (!ok) setRefusal(why || 'Could not switch to that device.');
    });
  }, []);

  return {
    choice,
    supported: choice?.supported !== false,
    wired,
    switching: serverSwitching && !capped,
    asking,
    blocked: choice?.blocked ?? null,
    audioHome: choice?.audio_home === 'remote' ? 'remote' : 'local',
    refusal,
    pick,
    dismiss: () => setRefusal(''),
  };
}
