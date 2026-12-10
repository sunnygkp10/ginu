/**
 * vori's capture-and-playback audio page (browser-audio design.md, Steps
 * 2-4b, extended for readiness reporting and reconnection in Step 4a).
 *
 * No React, no store, no state socket — this is deliberately not part of
 * the app bundle (`main.tsx`). It connects to `/audio` (Step 1's socket,
 * `vori/state/server.py`), acquires the microphone with the earphone
 * constraint set (§5.1), and streams mic frames up while playing whatever
 * speech/probe frames (kind 0x02/0x03) come back down through the
 * playback worklet (§1.3/§1.4), including the epoch-based flush cut that
 * makes barge-in a real cut rather than a fade.
 *
 * Posture (§4.3) is not decided here — the session measures the room over
 * this same seam (`vori/coupling.py`'s `measure_over_seam`) and tells this
 * page the verdict as a `posture` control. This page's job is only the
 * acquisition dance around that: report `posture:"unknown"` on the earphone
 * set until told otherwise, then RE-ACQUIRE (never `applyConstraints` —
 * whether WebKit can change `echoCancellation` on a live track is
 * unverified, §4.3) with the named posture's constraint set and say so in a
 * second hello. The same dance re-runs on a `devicechange` whose default
 * pair differs from what was last reported (§4.4).
 *
 * Frame wire format is design.md §1.2 / `vori/state/server.py`'s
 * `pack_audio_frame`: 8-byte header (version, kind, epoch u16 LE, seq u32
 * LE), then int16 LE mono payload. Epoch is always 0 on the way up.
 *
 * Step 4a adds what this page needs to live inside the hidden Tauri window
 * (design.md §3): a page-liveness heartbeat, socket reconnect with backoff,
 * and the five readiness states of §3.3, reported both to the shell (a
 * Tauri event) and to the session (a control frame on this same socket).
 * There is no button click to wait for here — a hidden window has nobody to
 * click it — but the pipeline no longer starts itself on load either.
 * Under the shell it waits to be *armed* (onboarding design §7.1): the
 * first `getUserMedia` is what raises the macOS microphone dialog, and on
 * load that put the dialog in front of the user before the agreement they
 * had not yet accepted. See the bottom of this file. In a plain browser
 * tab — the developer door, design.md §7.2 — nothing arms anything, so the
 * page starts itself as before and the "start listening" button re-runs
 * the same path in case autoplay blocked it.
 * "Hidden", means hidden between acquisitions rather than
 * hidden always: WebKit will not hand a microphone to a window that isn't
 * shown at the instant `getUserMedia` is called, so every acquisition on
 * this page goes through `acquire.ts`, which shows this window off-screen
 * for the call and hides it again. Read that module's header before
 * touching anything on the acquisition path — the measurement it rests on
 * is not something the code can hint at, and the failure it prevents is a
 * `getUserMedia` that never settles and never rejects.
 */

import { refreshKey, withKey } from '../connection/launchKey';
import { acquireForPosture, EARPHONE_CONSTRAINTS, type Posture } from './acquire';

const AUDIO_FRAME_VERSION = 0x01;
const AUDIO_KIND_MIC = 0x01;
const AUDIO_KIND_SPEECH = 0x02;
const AUDIO_KIND_PROBE = 0x03;

function packMicFrame(seq: number, pcm: Float32Array): ArrayBuffer {
  const payload = new Int16Array(pcm.length);
  for (let i = 0; i < pcm.length; i++) {
    const s = Math.max(-1, Math.min(1, pcm[i]));
    payload[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  const frame = new ArrayBuffer(8 + payload.byteLength);
  const view = new DataView(frame);
  view.setUint8(0, AUDIO_FRAME_VERSION);
  view.setUint8(1, AUDIO_KIND_MIC);
  view.setUint16(2, 0, true); // epoch: zero on the way up (design.md §1.2)
  view.setUint32(4, seq >>> 0, true);
  new Int16Array(frame, 8).set(payload);
  return frame;
}

/** The down-direction twin of `packMicFrame`: an `/audio` binary frame ->
 * `{kind, epoch, seq, samples}` with `samples` already int16 LE -> float32
 * in [-1, 1) (design.md §1.2), for the playback worklet. `null` for
 * anything too short or the wrong version, mirroring
 * `vori/state/server.py`'s `unpack_audio_frame`. */
function unpackDownFrame(
  buf: ArrayBuffer,
): { kind: number; epoch: number; seq: number; samples: Float32Array } | null {
  if (buf.byteLength < 8) return null;
  const view = new DataView(buf);
  if (view.getUint8(0) !== AUDIO_FRAME_VERSION) return null;
  const kind = view.getUint8(1);
  const epoch = view.getUint16(2, true);
  const seq = view.getUint32(4, true);
  const ints = new Int16Array(buf, 8);
  const samples = new Float32Array(ints.length);
  for (let i = 0; i < ints.length; i++) samples[i] = ints[i] / 32768.0;
  return { kind, epoch, seq, samples };
}

/** Engine name for the hello (design.md §1.6) — a UA sniff, not a feature
 * test, because it's reporting *what this page is running in*, not
 * deciding behaviour from it. */
function detectEngine(): string {
  const ua = navigator.userAgent;
  if (/Chrome\//.test(ua) || /Chromium\//.test(ua)) return 'chromium';
  if (/AppleWebKit\//.test(ua) && !/Chrome\//.test(ua)) return 'webkit';
  if (/Gecko\//.test(ua) && /Firefox\//.test(ua)) return 'gtk';
  return 'unknown';
}

/** The system default device of `kind` from `enumerateDevices()` — label
 * and `groupId`, the pair `device_key()` (F6, design.md §4.3) keys on.
 * Best-effort: an engine that won't say is reported as empty, not
 * guessed. */
async function defaultDevice(
  kind: 'audioinput' | 'audiooutput',
): Promise<{ label: string; groupId: string }> {
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    const matches = devices.filter((d) => d.kind === kind);
    const preferred = matches.find((d) => d.deviceId === 'default') ?? matches[0];
    return { label: preferred?.label ?? '', groupId: preferred?.groupId ?? '' };
  } catch {
    return { label: '', groupId: '' };
  }
}

// -- Step 4a: readiness, the heartbeat, and the socket's own lifecycle -----

type ReadinessState = 'loading' | 'mic-denied' | 'mic-silent' | 'no-session' | 'ready';

interface TauriGlobal {
  event?: {
    listen: (name: string, cb: (event: { payload: unknown }) => void) => void;
    emit: (name: string, payload?: unknown) => void;
  };
}
// Feature-detected exactly like main.tsx does — a plain browser tab (the
// developer door, design.md §7.2) has no __TAURI__ and skips all of it.
const tauri = (window as unknown as { __TAURI__?: TauriGlobal }).__TAURI__;

// design.md §3.4: the shell's heartbeat supervisor destroys and rebuilds
// this window if it hears nothing for 8s (vori-desktop/src-tauri/src/
// lib.rs, AUDIO_HEARTBEAT_TIMEOUT). Started immediately, before the socket
// or the microphone resolve — this is a PAGE-liveness signal, not an
// audio-readiness one, on purpose: a macOS TCC microphone prompt has been
// observed sitting unanswered for up to 509s, and coupling the
// heartbeat to mic/socket state would make every one of those seconds
// look like a dead page to the supervisor. Keep this decoupled.
if (tauri?.event) {
  setInterval(() => tauri.event?.emit('vori://audio-alive', null), 2000);
}

let socket: WebSocket | null = null;
let currentState: ReadinessState = 'loading';

function sendControl(msg: Record<string, unknown>): void {
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify(msg));
  }
}

/** design.md §3.3: every readiness transition, twice — to the shell as a
 * Tauri event (always, when one exists) and to the session as a `state`
 * control frame on this same socket (only once a socket is actually open;
 * `sendControl` no-ops otherwise, which is exactly right for `no-session`
 * — the one state that, by definition, has no socket to ride). */
function report(setStatus: (s: string) => void, state: ReadinessState, detail = ''): void {
  currentState = state;
  setStatus(detail ? `${state} — ${detail}` : state);
  tauri?.event?.emit('vori://audio', { state, detail });
  sendControl({ kind: 'state', state, detail });
}

// design.md §1.6/§3.4 + the sequence
// for `/ws`, duplicated here rather than imported — this page shares
// nothing with the main app's connection class (design.md §2.2, "no
// store, no state socket"). Held at its last step rather than giving up
// after a fixed budget the way the main app's connection does: there is
// no retry button in a hidden window, so "stop trying" here would be
// permanent, and a Python restart is exactly the case this exists for.
const BACKOFF_MS = [500, 1000, 2000, 4000, 8000];

function connectOnce(): Promise<WebSocket> {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(withKey(`ws://${location.host}/audio`));
    ws.binaryType = 'arraybuffer';
    ws.addEventListener('open', () => resolve(ws), { once: true });
    ws.addEventListener('error', () => reject(new Error('socket error')), { once: true });
  });
}

/** Keeps exactly one `/audio` connection alive for the page's lifetime,
 * retrying with backoff on every drop (design.md §1.6's reconnect, §3.4's
 * "the socket drops while the page lives"). `onOpen` fires on the first
 * connect and every reconnect alike — from the rest of the page's point of
 * view those are the same event. */
function keepConnected(setStatus: (s: string) => void, onOpen: (ws: WebSocket) => void): void {
  let attempt = 0;
  const tryConnect = () => {
    connectOnce().then(
      (ws) => {
        attempt = 0;
        socket = ws;
        ws.addEventListener('close', () => {
          if (socket === ws) socket = null;
          report(setStatus, 'no-session', 'socket closed');
          scheduleRetry();
        });
        onOpen(ws);
      },
      () => {
        report(setStatus, 'no-session', 'socket error');
        void refreshKey();
        scheduleRetry();
      },
    );
  };
  const scheduleRetry = () => {
    const delay = BACKOFF_MS[Math.min(attempt, BACKOFF_MS.length - 1)];
    attempt += 1;
    setTimeout(tryConnect, delay);
  };
  tryConnect();
}

async function main(setStatus: (s: string) => void): Promise<void> {
  report(setStatus, 'loading');

  let micReady = false;
  let ctx: AudioContext | null = null;
  let capture: AudioWorkletNode | null = null;
  let playback: AudioWorkletNode | null = null;
  let currentSource: MediaStreamAudioSourceNode | null = null;
  let currentTrack: MediaStreamTrack | null = null;
  let currentPosture: Posture | 'unknown' = 'unknown';
  let currentConstraints: MediaTrackConstraints = EARPHONE_CONSTRAINTS;
  let currentSettings: MediaTrackSettings | null = null;
  let reportedInput = { label: '', groupId: '' };
  let reportedOutput = { label: '', groupId: '' };
  let seq = 0;

  // design.md §3.3's `mic-silent` check — the browser-side analogue of
  // `aec.py self_check`'s `peak < 1e-6`: a track can resolve and still
  // carry nothing but exact digital zeros (macOS granting a stream that
  // isn't actually wired to the microphone). Sample the first ~512ms of
  // real capture frames before calling a track worth trusting; a stray
  // sample of real thermal noise clears this by orders of magnitude, same
  // threshold as the native check. Reset on every (re)acquire (`applyStream`
  // below) — a posture switch or a device change hands this a genuinely
  // different track, which earns its own verdict rather than inheriting the
  // old one.
  const SILENCE_CHECK_FRAMES = 16; // 16 * 32ms ≈ 512ms
  let framesSeen = 0;
  let peak = 0;
  let silenceChecked = false;

  const ensureAudioGraph = async (): Promise<void> => {
    if (ctx) return;
    ctx = new AudioContext();
    // ASSUMPTION 21 (design.md §3.6) — MEASURED, and it is a non-problem.
    // Every run, including the ones in a
    // window that had never been shown, reports `state0: "suspended"`,
    // `state1: "running"`, `resumeError: null`. `resume()` with no user
    // gesture works in WKWebView. The thing this comment used to fear is
    // not what breaks; what breaks is the acquisition itself in a window
    // that isn't shown, which `acquire.ts` now handles.
    await ctx.resume();
    await ctx.audioWorklet.addModule(`${import.meta.env.BASE_URL}audio-capture-worklet.js`);
    await ctx.audioWorklet.addModule(`${import.meta.env.BASE_URL}audio-playback-worklet.js`);
    capture = new AudioWorkletNode(ctx, 'vori-capture', {
      numberOfInputs: 1,
      numberOfOutputs: 0,
      channelCount: 1,
      channelCountMode: 'explicit',
    });
    playback = new AudioWorkletNode(ctx, 'vori-playback', {
      numberOfInputs: 0,
      numberOfOutputs: 1,
      outputChannelCount: [ctx.destination.channelCount],
    });
    playback.connect(ctx.destination);
    playback.port.onmessage = (e: MessageEvent<{ kind: string } & Record<string, unknown>>) => {
      if (e.data?.kind === 'consumed') sendControl(e.data);
    };
    capture.port.onmessage = (e: MessageEvent<Float32Array>) => {
      const frame = e.data;
      if (!silenceChecked) {
        for (let i = 0; i < frame.length; i++) {
          const a = Math.abs(frame[i]);
          if (a > peak) peak = a;
        }
        framesSeen += 1;
        if (framesSeen >= SILENCE_CHECK_FRAMES) {
          silenceChecked = true;
          if (peak < 1e-6) {
            report(setStatus, 'mic-silent', 'the capture stream is silent');
          } else {
            report(setStatus, 'ready');
          }
        }
      }
      // Sent regardless of the silence verdict — a silent frame is still
      // a real frame (the `FrameSource` contract's "silence as zeros,
      // never a gap", design.md §1.3), and the session's own watchdog is
      // what notices a dead mic, not this page withholding frames.
      if (socket && socket.readyState === WebSocket.OPEN) {
        socket.send(packMicFrame(seq, frame));
        seq = (seq + 1) >>> 0;
      }
    };
  };

  // `applyStream` swaps the capture worklet's input, not the worklet
  // itself — the node stays alive across a reacquire, only what feeds it
  // changes, the same live-swap shape `Ears.rebind_source` uses on the
  // Python side.
  function applyStream(stream: MediaStream): { track: MediaStreamTrack; settings: MediaTrackSettings } {
    if (!ctx || !capture) throw new Error('audio graph not ready');
    const track = stream.getAudioTracks()[0];
    const source = ctx.createMediaStreamSource(stream);
    source.connect(capture);
    if (currentSource !== null) currentSource.disconnect();
    // The old track is only stopped once the new one is live — a reacquire
    // that fails partway must not leave this page deaf (design.md §4.4
    // doesn't say to tolerate a gap, and there's no reason to invent one).
    if (currentTrack !== null && currentTrack !== track) currentTrack.stop();
    currentSource = source;
    currentTrack = track;
    track.addEventListener('ended', () => report(setStatus, 'mic-denied', 'microphone lost'));
    framesSeen = 0;
    peak = 0;
    silenceChecked = false;
    return { track, settings: track.getSettings() };
  }

  const sendHello = async (state: ReadinessState): Promise<void> => {
    if (!currentTrack || !ctx || !currentSettings) return;
    const output = await defaultDevice('audiooutput');
    const input = {
      label: currentTrack.label,
      groupId: (currentSettings as MediaTrackSettings & { groupId?: string }).groupId ?? '',
    };
    reportedInput = input;
    reportedOutput = output;
    sendControl({
      kind: 'hello',
      engine: detectEngine(),
      ua: navigator.userAgent,
      posture: currentPosture,
      constraints: { audio: currentConstraints },
      settings: currentSettings,
      context: {
        sampleRate: ctx.sampleRate,
        baseLatency: ctx.baseLatency ?? null,
        outputLatency: (ctx as AudioContext & { outputLatency?: number }).outputLatency ?? null,
      },
      devices: { input, output },
      state,
    });
  };

  // -- the acquisition flow (design.md §4.3) -------------------------------
  // `acquireForPosture` shows this window off-screen for the duration of
  // every `getUserMedia` and hides it again (acquire.ts — WebKit will not
  // capture in a window that isn't shown at that instant). A window
  // manoeuvre that fails doesn't stop the acquisition, so it reports
  // through the readiness channel instead: every caller below is in
  // `loading` at the moment this can fire, and `loading` with a reason is
  // exactly what a shell or session watching this window wants to see if
  // the acquisition then never lands.
  const warnGate = (message: string) => report(setStatus, 'loading', message);

  // Posture is unknown until the session says otherwise; this always
  // acquires on the earphone set (no canceller in the path) so the probe
  // — played and captured over this same connection, session-side — hears
  // the room truthfully rather than through whatever the canceller left of
  // it (coupling.py's own reasoning for why this can't be measured later).
  const acquireUnknown = async (): Promise<void> => {
    await ensureAudioGraph();
    let stream: MediaStream;
    try {
      const acquired = await acquireForPosture('earphones', warnGate);
      stream = acquired.stream;
      currentConstraints = acquired.constraints;
    } catch (e) {
      report(setStatus, 'mic-denied', e instanceof Error ? e.message : String(e));
      return;
    }
    currentPosture = 'unknown';
    const { settings } = applyStream(stream);
    currentSettings = settings;
    micReady = true;
    await sendHello('loading'); // the real verdict follows once the silence check lands
  };

  const acquireForDecidedPosture = async (posture: Posture): Promise<void> => {
    report(setStatus, 'loading', `switching to ${posture} constraints`);
    await ensureAudioGraph();
    let stream: MediaStream;
    try {
      const acquired = await acquireForPosture(posture, warnGate);
      stream = acquired.stream;
      currentConstraints = acquired.constraints;
    } catch (e) {
      report(setStatus, 'mic-denied', e instanceof Error ? e.message : String(e));
      return;
    }
    currentPosture = posture;
    const { settings } = applyStream(stream);
    currentSettings = settings;
    micReady = true;
    await sendHello('loading');
  };

  // Wired once per socket (design.md §1.3/§1.4's down direction, plus §4.3's
  // probe/posture controls): flush and speech/probe binary frames go to the
  // playback worklet; `probe` is a status note (the probe itself travels as
  // ordinary frames on the pipeline already running); `posture` re-runs the
  // acquisition flow on the named constraint set.
  const wireSocket = (ws: WebSocket) => {
    ws.addEventListener('message', (e: MessageEvent) => {
      if (typeof e.data === 'string') {
        let msg: { kind?: string; epoch?: number; posture?: string };
        try {
          msg = JSON.parse(e.data);
        } catch {
          return;
        }
        if (msg.kind === 'flush' && typeof msg.epoch === 'number' && playback) {
          playback.port.postMessage({ type: 'flush', epoch: msg.epoch });
          return;
        }
        if (msg.kind === 'probe') {
          return;
        }
        if (msg.kind === 'posture' && (msg.posture === 'speakers' || msg.posture === 'earphones')) {
          acquireForDecidedPosture(msg.posture).catch((err) => {
            report(setStatus, 'mic-denied',
              `error switching posture: ${err instanceof Error ? err.message : String(err)}`);
          });
          return;
        }
        return;
      }
      if (!playback) return;
      const frame = unpackDownFrame(e.data as ArrayBuffer);
      if (frame === null) return;
      if (frame.kind !== AUDIO_KIND_SPEECH && frame.kind !== AUDIO_KIND_PROBE) return;
      // The worklet treats a probe frame identically to speech (design.md
      // §4.3) — the kind byte exists so a log can tell them apart, not so
      // playback branches on it.
      playback.port.postMessage(
        { type: 'frame', epoch: frame.epoch, seq: frame.seq, samples: frame.samples },
        [frame.samples.buffer],
      );
    });
  };

  keepConnected(setStatus, (ws) => {
    wireSocket(ws);
    if (!micReady) {
      acquireUnknown().catch((e) => {
        report(setStatus, 'mic-denied', e instanceof Error ? e.message : String(e));
      });
    } else {
      // A reconnect after the mic was already live (design.md §3.2: "a
      // Python restart is a few seconds of reconnect on the page's side
      // and nothing on the app's" — the track and the worklets are
      // untouched, only the socket needed replacing). Re-announce whatever
      // posture/state was already decided so the new session isn't left
      // guessing.
      report(setStatus, currentState === 'mic-silent' ? 'mic-silent' : 'ready');
      void sendHello(currentState);
    }
  });

  // -- device change (design.md §4.4) --------------------------------------
  // The default pair moving is the one event that invalidates a posture
  // decision already in hand — re-run the acquisition flow from "unknown"
  // and let the session re-decide (a cache hit answers instantly, a miss
  // plays the chime again).
  navigator.mediaDevices.addEventListener('devicechange', () => {
    void (async () => {
      const [input, output] = await Promise.all([
        defaultDevice('audioinput'),
        defaultDevice('audiooutput'),
      ]);
      if (input.label === reportedInput.label && input.groupId === reportedInput.groupId
          && output.label === reportedOutput.label && output.groupId === reportedOutput.groupId) {
        return;
      }
      report(setStatus, 'loading', 'audio device changed — reconnecting');
      try {
        await acquireUnknown();
      } catch (err) {
        report(setStatus, 'mic-denied',
          `error reacquiring after device change: ${err instanceof Error ? err.message : String(err)}`);
      }
    })();
  });
}

const startButton = document.getElementById('go') as HTMLButtonElement;
const statusEl = document.getElementById('status') as HTMLDivElement;
const setStatus = (s: string) => {
  statusEl.textContent = s;
};

// Step 4a: the hidden window has nobody to click this. The button (the
// plain-tab developer door, design.md §7.2) still exists for the one case
// autoplay policy can actually block on this page's own
// AudioContext.resume() in a non-Tauri Chrome tab — clicking it just
// re-runs the same start path a second time.
let started = false;
function start(): void {
  if (started) return;
  started = true;
  startButton.disabled = true;
  main(setStatus).catch((e) => {
    setStatus(`error: ${e instanceof Error ? e.message : String(e)}`);
    started = false;
    startButton.disabled = false;
  });
}

startButton.addEventListener('click', start);

// onboarding design §7.1: under the shell this page no longer starts
// itself. `main()` reaches getUserMedia, and getUserMedia at page load
// meant the macOS microphone dialog appeared at app launch — before the
// user had been shown the agreement, let alone accepted it (ON-1, ON-10).
// So the shell arms this page instead: at the first "Start conversation",
// or at launch for someone whose first run is already behind them.
//
// Two doors, because one is not enough. The event is the live signal. The
// `audio_armed` query is the latch, and it is what makes a *rebuilt*
// window work: the shell's heartbeat supervisor destroys and recreates
// this window when it wedges, and a page that only ever waited for an
// event would wait forever, having been born after the event was sent.
//
// In a plain browser tab there is no shell to arm anything, so the page
// starts itself exactly as before — the developer door is unchanged.
if (tauri?.event) {
  tauri.event.listen('vori://audio-arm', () => start());
  const invoke = (window as unknown as { __TAURI__?: { core?: { invoke: (c: string) => Promise<unknown> } } })
    .__TAURI__?.core?.invoke;
  void (async () => {
    try {
      if (invoke && (await invoke('audio_armed')) === true) start();
    } catch {
      // An older shell has no such command. Staying unarmed is the safe
      // failure: a missed arm is a click away, an unasked-for microphone
      // prompt is not.
    }
  })();
} else {
  start();
}
