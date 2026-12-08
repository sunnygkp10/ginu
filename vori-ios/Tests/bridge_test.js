/**
 * The injected bridge, run outside a browser.
 *
 * `NativeMicScript.swift` carries a page script as a Swift string literal,
 * which means nothing in the toolchain ever looks at it. This extracts it,
 * checks it parses, and exercises both audio paths against fakes: the
 * ScriptProcessor fallback through the whole IIFE, and the AudioWorklet
 * processor on its own with the globals the audio thread provides.
 *
 *   node vori-ios/Tests/bridge_test.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const swift = fs.readFileSync(path.join(__dirname, '..', 'Sources', 'NativeMicScript.swift'), 'utf8');
const start = swift.indexOf('#"""');
const end = swift.indexOf('"""#');
if (start < 0 || end < 0) {
  console.error('FAIL could not find the script literal in NativeMicScript.swift');
  process.exit(1);
}
const source = swift
  .slice(start + 4, end)
  .replace('\\#(enabled ? "true" : "false")', 'true');

let failures = 0;
function check(name, passed) {
  console.log((passed ? 'ok   ' : 'FAIL ') + name);
  if (!passed) failures++;
}

// ── fakes ────────────────────────────────────────────────────────────
class FakeParam { constructor() { this.value = 0; } }
class FakeNode {
  constructor() { this.outputs = []; }
  connect(target) { this.outputs.push(target); }
  disconnect() { this.outputs = []; }
  start() {}
}
class FakeConstantSource extends FakeNode { constructor() { super(); this.offset = new FakeParam(); } }
class FakeGain extends FakeNode { constructor() { super(); this.gain = new FakeParam(); } }
class FakeScriptProcessor extends FakeNode {
  constructor(size) { super(); this.size = size; this.onaudioprocess = null; }
  pull() {
    const data = new Float32Array(this.size);
    this.onaudioprocess({ outputBuffer: { getChannelData: () => data } });
    return data;
  }
}
class FakeStreamDestination extends FakeNode {
  constructor() { super(); this.stream = { id: 'bridged-stream' }; }
}

class FakeMediaStreamSource extends FakeNode {
  constructor(stream) { super(); this.stream = stream; }
}

const contexts = [];
class FakeAudioContext {
  constructor() {
    this.sampleRate = 48000;
    this.state = 'running';
    this.destination = new FakeNode();
    this.onstatechange = null;
    this.resumeCalls = 0;
    // Set by a test to make resume() refuse the way an interrupted context
    // on iOS does, for a given number of attempts.
    this.refuseResumes = 0;
    // Set by a test to make resume() return a promise that never settles,
    // which is what a backgrounded WKWebView actually does.
    this.hangResumes = 0;
    contexts.push(this);
  }
  /// WebKit's fourth state, and the one nothing used to recover from.
  interrupt() {
    this.state = 'interrupted';
    if (this.onstatechange) this.onstatechange();
  }
  resume() {
    this.resumeCalls++;
    if (this.hangResumes > 0) {
      this.hangResumes--;
      return new Promise(() => {});
    }
    if (this.refuseResumes > 0) {
      this.refuseResumes--;
      return Promise.reject(new Error('cannot resume while interrupted'));
    }
    const changed = this.state !== 'running';
    this.state = 'running';
    if (changed && this.onstatechange) this.onstatechange();
    return Promise.resolve();
  }
  createConstantSource() { return new FakeConstantSource(); }
  createGain() { return new FakeGain(); }
  createScriptProcessor(size) { this.processor = new FakeScriptProcessor(size); return this.processor; }
  createMediaStreamDestination() { this.dest = new FakeStreamDestination(); return this.dest; }
  createMediaStreamSource(stream) {
    this.source = new FakeMediaStreamSource(stream);
    return this.source;
  }
}

const posted = [];
// Real timers, because the resume ladder is built out of them and a fake
// that fires everything instantly would never test the retrying.
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

// WebKit's own capture, as reached by the fallback. `refuse` makes it say no
// the way a busy or unpermitted device would.
const device = { calls: 0, refuse: false, stopped: 0 };
function deviceCapture() {
  device.calls++;
  if (device.refuse) return Promise.reject(new Error('NotAllowedError'));
  return Promise.resolve({
    id: 'device-stream',
    getTracks: () => [{ stop: () => { device.stopped++; } }],
  });
}
const sandbox = {
  console,
  setInterval: () => 0,
  setTimeout,
  Date,
  atob: (b64) => Buffer.from(b64, 'base64').toString('binary'),
  Blob: function () {},
  URL: { createObjectURL: () => 'blob:fake' },
  CustomEvent: function (name, init) { this.type = name; this.detail = init && init.detail; },
  document: { hidden: false },
  addEventListener: () => {},
  dispatchEvent: () => {},
  localStorage: { getItem: () => null },
  AudioContext: FakeAudioContext,
  navigator: { mediaDevices: { getUserMedia: deviceCapture } },
  webkit: { messageHandlers: { voriNative: { postMessage: (m) => posted.push(m) } } },
  Float32Array, Int16Array, Uint8Array, Promise, Math, String, Error, Number,
};
sandbox.window = sandbox;

// ── the page half ────────────────────────────────────────────────────
vm.createContext(sandbox);
try {
  vm.runInContext(source, sandbox);
  check('the injected script runs', true);
} catch (error) {
  check('the injected script runs — ' + error.message, false);
  process.exit(1);
}

function pcmBase64(count, value) {
  const buffer = Buffer.alloc(count * 2);
  for (let i = 0; i < count; i++) {
    buffer.writeInt16LE(typeof value === 'function' ? value(i) : value, i * 2);
  }
  return buffer.toString('base64');
}

(async () => {
  const bridge = sandbox.window.__voriNative;

  const video = await sandbox.navigator.mediaDevices.getUserMedia({ audio: true, video: true });
  check('a video request still goes to the real device', video.id === 'device-stream');

  const audio = await sandbox.navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true } });
  check('an audio-only request gets the bridged stream', audio.id === 'bridged-stream');
  check('it fell back to ScriptProcessor without an AudioWorklet', bridge.status().mode === 'scriptprocessor');
  check('native was told to start capturing',
        posted.some((m) => m.type === 'micstart' && m.sampleRate === 48000));

  bridge.pcm(pcmBase64(960, (i) => Math.round(Math.sin(i / 20) * 20000)), 48000);
  check('a matched rate adds exactly its own frames', bridge.status().pushed === 960);

  const before = bridge.status().pushed;
  bridge.pcm(pcmBase64(480, 1000), 24000);
  const upsampled = bridge.status().pushed - before;
  check('24 kHz into a 48 kHz page roughly doubles (' + upsampled + ')',
        upsampled > 940 && upsampled < 965);

  const context = contexts[0];
  const drained = context.processor.pull();
  // The first queued sample is sin(0) — zero — so "not silent" is the claim,
  // not "starts loud".
  check('the ScriptProcessor drains the queue',
        drained.length === 2048 && drained.some((v) => v !== 0));

  bridge.pcm('not base64 at all!!', 48000);
  check('rubbish PCM is ignored rather than thrown', true);

  // ── the state nothing used to recover from ─────────────────────────
  // The page's AudioContext read `interrupted` for the whole
  // of the only window in which capture was alive, and the old unlock()
  // tested for `'suspended'` and nothing else, so it was never resumed. An
  // interrupted context renders no graph: no microphone, and no speaker
  // either, which is exactly what was reported.
  const ctx = contexts[0];
  const resumesBefore = ctx.resumeCalls;
  ctx.interrupt();
  await wait(400);
  check('an interrupted context is resumed, not left there', ctx.state === 'running');
  check('and it took a resume() call to do it', ctx.resumeCalls > resumesBefore);
  check('and the app is told it recovered',
        posted.some((m) => m.type === 'contextresumed' && m.from === 'interrupted'));

  // A resume that rejects is "not yet", not an answer. iOS refuses while
  // the interruption is still in force, so giving up on the first no would
  // leave the context dead for the rest of the session.
  posted.length = 0;
  ctx.refuseResumes = 2;
  ctx.state = 'interrupted';
  bridge.resumeAudio('test');
  await wait(1500);
  check('a resume that is refused twice keeps climbing the ladder',
        ctx.state === 'running');
  check('and reports how many attempts it took',
        posted.some((m) => m.type === 'contextresumed' && m.attempts >= 3));

  // The bug the first device run of this fix found, and the reason the
  // ladder is driven by the clock and not by the promise: in a backgrounded
  // WKWebView, resume() returns a promise that never settles. A ladder that
  // waited for it stopped dead AND left its latch set, so nothing else could
  // start one either — the context stayed suspended for thirty seconds on an
  // iPhone 13 with frames piling into a graph that was not rendering.
  posted.length = 0;
  ctx.hangResumes = 2;
  ctx.state = 'suspended';
  bridge.resumeAudio('test');
  await wait(1500);
  check('a resume() that never answers does not stall the ladder',
        ctx.state === 'running');
  check('and the recovery is reported',
        posted.some((m) => m.type === 'contextresumed' && m.from === 'suspended'));

  posted.length = 0;
  ctx.hangResumes = 99;
  ctx.state = 'suspended';
  bridge.resumeAudio('first');
  await wait(200);
  bridge.resumeAudio('second');
  const callsMidLadder = ctx.resumeCalls;
  await wait(4600);
  check('a ladder that gets nothing back still gives up and says so',
        posted.some((m) => m.type === 'contextstuck' && m.state === 'suspended'));
  check('and it kept calling resume() rather than waiting on the first one',
        ctx.resumeCalls > callsMidLadder);
  ctx.hangResumes = 0;
  posted.length = 0;
  bridge.resumeAudio('after');
  await wait(300);
  check('and the latch is clear afterwards, so the next attempt can run',
        ctx.state === 'running');


  // ── the fallback that used to be a lie ─────────────────────────────
  //
  // The old code logged "the page falls back to WebKit's microphone" and
  // did nothing at all to bring that about. Now the app asks, and the page
  // rewires WebKit's capture into the same destination node the page is
  // already holding — so the track the page put on the peer connection
  // keeps working, with a different source behind it.
  posted.length = 0;
  const callsBefore = device.calls;
  const destination = ctx.dest;
  bridge.useDeviceMic(true);
  await wait(20);
  check('the fallback actually asks WebKit for a microphone', device.calls === callsBefore + 1);
  check('and says it is active', posted.some((m) => m.type === 'fallbackactive'));
  check('and WebKit\'s capture is wired into the track the page already holds',
        ctx.source instanceof FakeMediaStreamSource && ctx.source.outputs.includes(destination));
  check('the page keeps the very same track — nothing has to renegotiate',
        ctx.dest === destination);

  const frozen = bridge.status().pushed;
  bridge.pcm(pcmBase64(960, 1000), 48000);
  check('native frames stop counting while the page is on WebKit, so the ' +
        'liveness check cannot be fooled into calling a dead path healthy',
        bridge.status().pushed === frozen);
  check('and status says which microphone it is on', bridge.status().fallback === true);

  posted.length = 0;
  bridge.useDeviceMic(false);
  await wait(20);
  check('leaving the fallback stops WebKit\'s track', device.stopped > 0);
  check('and reconnects the native node to the same destination',
        contexts[0].processor.outputs.includes(destination));
  check('and says so', posted.some((m) => m.type === 'fallbackleft'));
  check('native frames count again once it is back', (() => {
    const before = bridge.status().pushed;
    bridge.pcm(pcmBase64(960, 1000), 48000);
    return bridge.status().pushed === before + 960;
  })());

  posted.length = 0;
  device.refuse = true;
  bridge.useDeviceMic(true);
  await wait(20);
  check('a fallback WebKit also refuses is reported as no microphone at all, ' +
        'rather than logged as a recovery that did not happen',
        posted.some((m) => m.type === 'fallbackfailed'));
  check('and it does not claim to be active',
        !posted.some((m) => m.type === 'fallbackactive'));
  device.refuse = false;
  bridge.useDeviceMic(false);

  // ── the worklet half, on its own ───────────────────────────────────
  const worklet = source.match(/var WORKLET_SOURCE = \[([\s\S]*?)\]\.join\('\\n'\);/);
  check('the worklet source is findable', !!worklet);
  if (worklet) {
    /* eslint-disable no-eval */
    const moduleSource = eval('[' + worklet[1] + ']').join('\n');
    const registry = {};
    class AudioWorkletProcessor {
      constructor() { this.port = { onmessage: null, postMessage() {} }; }
    }
    const workletContext = {
      AudioWorkletProcessor,
      registerProcessor: (name, ctor) => { registry[name] = ctor; },
      Float32Array, console, sampleRate: 48000,
    };
    vm.createContext(workletContext);
    vm.runInContext(moduleSource, workletContext);
    check('the worklet registers as vori-mic', !!registry['vori-mic']);

    const processor = new registry['vori-mic']();
    const silent = [new Float32Array(128)];
    processor.process([], [silent], {});
    check('an empty ring renders silence', silent[0].every((v) => v === 0));

    processor.port.onmessage({ data: Float32Array.from([0.1, 0.2, 0.3, 0.4]) });
    const played = [new Float32Array(128)];
    processor.process([], [played], {});
    check('samples come out in the order they went in',
          Math.abs(played[0][0] - 0.1) < 1e-6 && Math.abs(played[0][3] - 0.4) < 1e-6);
    check('and the rest of the quantum is silence', played[0][4] === 0 && played[0][127] === 0);

    const flood = new Float32Array(96000);
    for (let i = 0; i < flood.length; i++) flood[i] = i;
    processor.port.onmessage({ data: flood });
    const after = [new Float32Array(128)];
    processor.process([], [after], {});
    check('an overflowing ring keeps the newest second', after[0][0] === 48000);
    check('a missing output channel does not kill the processor',
          processor.process([], [[]], {}) === true);
  }

  console.log(failures === 0 ? 'bridge: all checks passed' : 'bridge: ' + failures + ' failed');
  process.exit(failures ? 1 : 0);
})();
