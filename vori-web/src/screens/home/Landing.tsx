import { InlineAlert } from '../../components/InlineAlert';
import { PendingButton } from '../../components/PendingButton';
/**
 * The landing (home brief 10r §2): the session has not started and the
 * page says so. Centred and sparse — the plain face before the heading,
 * the two-tier written greeting (heading in --listening, the one place
 * that colour carries text, because the greeting IS the presence while
 * the mic is dead), a typed input with the send button beside it on one row, one
 * primary button with a WAVEFORM (never a mic — the mic glyph is the mute
 * control), the wake word stated, the real meter idle, and the one
 * optional line: a task parked on the user. Three doors, one session.
 *
 * R finding D: `voice_enter` now refuses up front when the chosen
 * engine's CLI is confirmed signed out, rather than letting Start
 * conversation open the mic and find out mid-turn (the crash a real box
 * hit). The refusal lands here as a plain line beside the button, with a
 * Sign In action when one is known — the same `cli_login` door Settings ›
 * Engine and the Prerequisites screen use.
 */

import { AudioWaveform, Send } from 'lucide-react';
import { useEffect, useRef, useState, type RefObject } from 'react';
import { useNavigate } from 'react-router-dom';
import { tauriCore } from '../../app/desktop';
import { connection } from '../../connection/connection';
import { pendingAct } from '../../components/pendingAction';
import { Button } from '../../components/Button';
import { DownloadLine, warmupText } from '../../components/DownloadLine';
import { Plinth } from '../../components/Face';
import { NotWiredButton } from '../../components/NotWired';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useAgents, useMachine, useSession, useSettings } from '../../store/slices';
import { useWired } from '../../store/wired';
import { ICON } from '../../components/icons'
import { TextField } from '../../components/Field';

// onboarding design §7.2, ON-10: a TCC dialog can sit open for a long time
// (measured up to 509s) before the person answers it. `undetermined` isn't
// a failure, but silence past this fixed page-side timer reads as one, so
// the button explains what it's waiting on.
const MIC_PENDING_COPY_DELAY_MS = 5000;

function Elapsed({ since }: { since: number }) {
  const [, tick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, []);
  const s = Math.max(0, Math.floor(Date.now() / 1000 - since));
  return <>{s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m` : `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`}</>;
}

export function Landing({ markRef }: { markRef?: RefObject<HTMLSpanElement> }) {
  const navigate = useNavigate();
  const session = useSession((s) => s.data);
  const agents = useAgents((s) => s.data.agents) ?? {};
  const engine = useSettings((s) => s.data.engine);
  const sayWired = useWired({ acts: ['say'] });
  const voiceWired = useWired({ acts: ['voice_enter'] });
  const signInWired = useWired({ acts: ['cli_login'] });
  const [text, setText] = useState('');
  // Pressed before `models_ready` flipped (app-owns D10): the button
  // holds its own loader and enters the moment it does, rather than the
  // press doing nothing and the person wondering if it registered.
  const [starting, setStarting] = useState(false);
  const micPermission = useMachine((s) => s.data.mic_permission);
  const [micDialogPending, setMicDialogPending] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const greeting = session.greeting ?? { heading: '', body: '' };
  const parked = Object.values(agents).find((r) => r.status === 'blocked');
  const modelsReady = session.models_ready === true;
  // graceful-failure audit §1 #11: `models_ready` never flips once the
  // speech-model download itself failed, so waiting on it alone pulsed
  // "warming up…" forever — right next to `DownloadLine`'s own "Text
  // works" for the same failure. A weights error is nothing left to wait
  // on; proceeding is exactly what that reassurance already promises.
  const weightsFailed = session.weights?.stage === 'error';
  const readyToEnter = modelsReady || weightsFailed;

  // R finding D: a signed-out CLI used to reach a real turn before failing
  // there, bouncing the whole session back to this screen with nothing on
  // it to say why. `voice_enter` now refuses up front instead — this is
  // just where that refusal lands. `currentCli` is looked up independently
  // of the refusal text so the Sign In button never depends on parsing it.
  const [voiceError, setVoiceError] = useState('');
  const [signingIn, setSigningIn] = useState(false);
  const [signInNote, setSignInNote] = useState('');
  const currentCli = engine?.availability?.find((a) => a.id === engine.platform);
  const showSignIn = Boolean(voiceError) && Boolean(currentCli?.login)
    && currentCli?.auth !== 'authenticated';

  useEffect(() => {
    // Guarded even though `apply` (store/slices.ts) now merges schema
    // defaults onto whatever an older server sends: this is the read site
    // the graceful-failure audit actually traced the crash to, and a
    // second guard here costs nothing.
    if (micPermission?.state !== 'undetermined') {
      setMicDialogPending(false);
      return;
    }
    const t = setTimeout(() => setMicDialogPending(true), MIC_PENDING_COPY_DELAY_MS);
    return () => clearTimeout(t);
  }, [micPermission?.state]);

  const send = () => {
    const t = text.trim();
    if (!t) return;
    return pendingAct('say', { text: t }, (ok) => { if (ok) setText(''); });
  };

  // onboarding design §4.5/§7.1: the first "Start conversation" is also
  // the first time the audio window is armed, in the app only — a plain
  // browser tab has no `__TAURI__` and `arm_audio` is simply absent there.
  const enterVoice = () => {
    tauriCore()?.invoke('arm_audio').catch(() => { /* older shell, or none */ });
    setVoiceError('');
    return pendingAct('voice_enter', {}, (ok, why) => {
      if (!ok) setVoiceError(why || 'could not start the conversation');
    });
  };

  const runSignIn = () => {
    if (!signInWired.wired || !currentCli) return;
    setSigningIn(true);
    setSignInNote('');
    connection.act('cli_login', { platform: currentCli.id }, (ok, why) => {
      setSigningIn(false);
      setSignInNote(why || (ok ? 'sign-in opened' : 'could not open sign-in'));
    });
  };

  useEffect(() => {
    if (starting && readyToEnter) {
      setStarting(false);
      enterVoice();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per flip
  }, [starting, readyToEnter]);

  const onStart = () => {
    if (readyToEnter) { enterVoice(); return; }
    setStarting(true);
  };

  return (
    <div className="relative flex h-full flex-col items-center justify-center gap-xl px-2xl text-center">
      {/* the landing has no header of its own to hang chrome on, so the
          one ⓘ every user-facing surface gets (project rule) sits in the
          corner instead — Home's own entry, since this IS Home before a
          session starts */}
      <div className="absolute right-3 top-3"><InfoIcon surface="home" /></div>
      <div className="flex max-w-xl flex-col items-center gap-sm">
        <h1 className="flex items-center gap-md text-display" style={{ color: 'var(--listening)' }}>
          <span ref={markRef} aria-hidden className="font-mono text-title">◉‿◉</span>
          {greeting.heading || 'Ready when you are.'}
        </h1>
        {greeting.body && <p className="text-body text-fg-muted">{greeting.body}</p>}
        {/* The speech models, if they are still arriving (onboarding §6).
            Draws nothing on a warm cache, which is every launch after the
            first. */}
        <DownloadLine />
        {/* `session.ears` (session.py `_publish_ears_unavailable`): a box
            with no working input device still has a session, just not a
            voice one — the log already says so ("no microphone — type at
            the prompt"), and until now the page said nothing at all. */}
        {session.ears?.status === 'unavailable' && (
          <p role="status" className="text-body" style={{ color: 'var(--accent-text)' }}>
            No microphone found — type your message below instead.
          </p>
        )}
        {/* `session.mouth` (session.py `_publish_voice_unavailable`): the
            sibling notice for the output leg — no speech synthesiser on
            this machine. Typing and reading replies both still work. */}
        {session.mouth?.status === 'unavailable' && (
          <p role="status" className="text-body" style={{ color: 'var(--accent-text)' }}>
            Voice isn't available on this machine — you can still type and read replies here.
          </p>
        )}
      </div>

      <div className="flex w-full max-w-md flex-col items-center gap-md">
        <div className="flex w-full items-center gap-sm">
          <TextField
            ref={inputRef}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && send()}
            placeholder="type a message…"
            disabled={!sayWired.wired}
            className="flex-1"
          />
          <PendingButton
            aria-label="send"
            disabled={!sayWired.wired || !text.trim()}
            onClick={send}
            className="flex h-[38px] w-[38px] shrink-0 items-center justify-center rounded-md transition disabled:cursor-not-allowed disabled:opacity-50"
            style={{ background: 'var(--fg)', color: 'var(--bg)' }}
          >
            <Send size={ICON.control} strokeWidth={1.5} />
          </PendingButton>
        </div>
        <button
          disabled={!voiceWired.wired || starting}
          // Door 1 (app-owns steps 5/6, onboarding design §4.5): entering
          // voice and greeting is `voice_enter`'s alone now — it used to be
          // `mic_mute {on: false}` standing in for the door, before there
          // was a real one.
          onClick={onStart}
          className="flex items-center gap-sm rounded-md px-lg py-sm text-body font-medium transition disabled:cursor-not-allowed disabled:opacity-50"
          style={{ background: 'var(--fg)', color: 'var(--bg)' }}
        >
          {micDialogPending ? (
            <>
              <span aria-hidden className="vori-task-pulse h-1.5 w-1.5 rounded-pill" style={{ background: 'var(--bg)' }} />
              waiting for the microphone permission dialog
            </>
          ) : starting ? (
            <>
              <span aria-hidden className="vori-task-pulse h-1.5 w-1.5 rounded-pill" style={{ background: 'var(--bg)' }} />
              {warmupText(session.weights)}
            </>
          ) : (
            <><AudioWaveform size={ICON.control} strokeWidth={1.5} /> Start conversation</>
          )}
        </button>
        {voiceError && (
          <div className="flex flex-col items-center gap-sm">
            <InlineAlert tone="error" bare>{voiceError}</InlineAlert>
            {showSignIn && (
              signInWired.wired
                ? (
                  <Button pending={signingIn} variant="secondary" size="compact" disabled={signingIn} onClick={runSignIn}>
                    {signingIn ? 'opening…' : 'Sign in'}
                  </Button>
                )
                : <NotWiredButton label="Sign in" />
            )}
            {signInNote && <p className="text-body text-fg-muted">{signInNote}</p>}
          </div>
        )}
        <span className="font-mono text-body text-fg-faint">
          or just say <span style={{ color: 'var(--listening)' }}>“hey Ginu”</span>
        </span>
      </div>

      <div className="flex items-center gap-md">
        <Plinth activity="muted" />
        <span className="font-mono text-body text-fg-faint">idle · mic off until you start</span>
      </div>

      {parked && (
        <button
          onClick={() => navigate(`/tasks?task=${encodeURIComponent(parked.label)}`)}
          className="flex items-center gap-sm font-mono text-body text-fg-muted transition hover:text-fg"
        >
          <span aria-hidden className="inline-block h-1.5 w-1.5 rounded-pill" style={{ background: 'var(--accent)' }} />
          {parked.title || parked.label} is waiting on your answer · <Elapsed since={parked.blocked_since || parked.updated_at} />
        </button>
      )}
    </div>
  );
}
