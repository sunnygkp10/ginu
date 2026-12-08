import Foundation

/// The page-side half of the native microphone.
///
/// WHY THIS EXISTS. WKWebView mutes `getUserMedia` capture the moment the
/// host app is backgrounded or the screen locks. That is not a bug we can
/// configure away — WebKit bug 241480 has been open since 2022, Microsoft
/// document it as a known issue of their WebView calling SDK, and an Apple
/// DTS engineer's answer on the subject is "for background calling, abandon
/// WKWebView and implement native audio streaming". Inbound audio keeps
/// playing; only capture dies. So capture is the one hop this app moves out
/// of the web process and into Swift.
///
/// WHAT IT DOES. Injected at document start, it replaces
/// `navigator.mediaDevices.getUserMedia` with a function that hands the page
/// a `MediaStreamAudioDestinationNode` track instead of a device track. The
/// samples in that track come from `MicBridge` — AVAudioEngine, the app's
/// own capture, which the `audio` background mode keeps alive with the
/// screen off. Everything downstream of the track is unchanged: vori-web
/// still calls `getUserMedia` in exactly one place (`remote/micHold.ts`),
/// still puts the track on the peer connection, still stops it on release.
/// The bundle on the server needs no change and does not know.
///
/// WHY A WEB AUDIO TRACK IS SAFE TO SEND. A locally generated
/// `MediaStreamAudioDestinationNode` track is the known-good shape for
/// WebRTC in Safari — it is the documented workaround for tracks Safari
/// otherwise refuses to transmit.
///
/// THE STATE THAT MUST NEVER BE PERMANENT. WebKit adds a fourth
/// `AudioContext.state` to the three the spec defines: `interrupted`. An
/// interrupted context does not render, which kills the outbound track AND
/// the page's own playback — the "no speaker and no mic" that was reported.
/// The old `unlock()` here tested for `'suspended'` and only `'suspended'`, so
/// an interrupted context was never resumed by anything and the session simply
/// stayed dead. Now three things resume it: the context's own `statechange`
/// event, the heartbeat, and the app on interruption-end and foreground
/// return. Each goes through one bounded retry ladder and says out loud
/// whether the context actually reached `running`, because a resume that
/// silently failed is the failure this whole file exists to stop.
///
/// FAILURE IS ALWAYS BACKWARDS. Every step degrades to the previous one:
/// AudioWorklet → ScriptProcessor → the real `getUserMedia`. A page that
/// cannot build the bridge behaves exactly like the app without it.
enum NativeMicScript {

    /// `enabled` is the stored preference. The bridge is still installed
    /// when it is false — it just passes `getUserMedia` straight through —
    /// so the toggle can be flipped inside a session and take effect on the
    /// next connect without a reload.
    static func source(enabled: Bool) -> String {
        return #"""
(function () {
  'use strict';
  if (window.__voriNative) { return; }

  var ENABLED = \#(enabled ? "true" : "false");
  var HANDLER = 'voriNative';

  function post(msg) {
    try {
      if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers[HANDLER]) {
        window.webkit.messageHandlers[HANDLER].postMessage(msg);
      }
    } catch (e) {}
  }

  function log(m) {
    try { console.log('[vori-native] ' + m); } catch (e) {}
    post({ type: 'log', message: String(m) });
  }

  // The AudioWorklet module, as source. It runs on the audio rendering
  // thread, which is the reason to prefer it: main-thread timers are
  // throttled in a backgrounded web view and the rendering thread is not.
  var WORKLET_SOURCE = [
    'class VoriMic extends AudioWorkletProcessor {',
    '  constructor() {',
    '    super();',
    '    this.cap = 48000;',
    '    this.buf = new Float32Array(this.cap);',
    '    this.r = 0; this.w = 0; this.n = 0;',
    '    this.port.onmessage = (e) => {',
    '      const s = e.data;',
    '      if (!s || !s.length) { return; }',
    '      for (let i = 0; i < s.length; i++) {',
    '        if (this.n === this.cap) { this.r = (this.r + 1) % this.cap; this.n--; }',
    '        this.buf[this.w] = s[i]; this.w = (this.w + 1) % this.cap; this.n++;',
    '      }',
    '    };',
    '  }',
    '  process(inputs, outputs) {',
    '    const out = outputs[0] && outputs[0][0];',
    '    if (!out) { return true; }',
    '    for (let i = 0; i < out.length; i++) {',
    '      if (this.n > 0) { out[i] = this.buf[this.r]; this.r = (this.r + 1) % this.cap; this.n--; }',
    '      else { out[i] = 0; }',
    '    }',
    '    return true;',
    '  }',
    '}',
    'registerProcessor("vori-mic", VoriMic);'
  ].join('\n');

  var Mic = {
    ctx: null,
    node: null,
    dest: null,
    mode: 'none',
    building: null,
    queue: [],
    queued: 0,
    pushed: 0,
    rsPos: 0,
    rsPrev: 0,
    keepAlive: null,
    // { stream, source } while the page is on WebKit's own microphone.
    fallback: null,
    // Native told us its capture is gone; new acquisitions go to WebKit.
    deviceOnly: false,
    resuming: false,
    resumingSince: 0,
    resumes: 0,
    lastStuckLog: 0
  };

  var originalGetUserMedia = null;

  // ── resuming an interrupted or suspended context ───────────────────
  //
  // Five tries over about four seconds, and THE LADDER IS DRIVEN BY THE
  // CLOCK, NEVER BY THE PROMISE. `resume()` does not always answer: in a
  // backgrounded WKWebView on an iPhone, it returns
  // a promise that neither resolves nor rejects. A ladder that waits for
  // that promise before taking its next rung stops dead, and — worse —
  // leaves its "already resuming" latch set, so every later attempt returns
  // early too. That is exactly what happened on the first device run of
  // this fix: the context sat `suspended` for thirty seconds after the app
  // came back to the foreground while frames piled into a graph that was
  // not rendering. So the promise is fired and forgotten, and every verdict
  // comes from reading `ctx.state` on a timer.
  var RESUME_DELAYS = [0, 150, 400, 900, 1800];
  /// How long a `resume()` is given to take effect before the state is read.
  var RESUME_SETTLE = 120;
  /// A ladder that has not finished by now is abandoned so a later one can
  /// run. Belt and braces behind the clock-driven rungs.
  var RESUME_DEADLINE = 12000;

  function resumeAudio(reason) {
    if (!Mic.ctx) { return; }
    if (Mic.ctx.state === 'running') { return; }
    if (Mic.resuming && Date.now() - Mic.resumingSince < RESUME_DEADLINE) { return; }
    Mic.resuming = true;
    Mic.resumingSince = Date.now();
    var from = Mic.ctx.state;
    var attempt = 0;

    function rung() {
      if (!Mic.ctx) { Mic.resuming = false; return; }
      if (Mic.ctx.state === 'running') {
        Mic.resuming = false;
        Mic.resumes++;
        log('audio context resumed from ' + from + ' after ' + attempt +
            ' attempt(s) [' + reason + ']');
        post({ type: 'contextresumed', from: from, attempts: attempt });
        return;
      }
      if (attempt >= RESUME_DELAYS.length) {
        Mic.resuming = false;
        // The heartbeat starts a fresh ladder every second, so this is a
        // report, not a surrender. Rate-limited so a long interruption
        // does not bury the rest of the log.
        var now = Date.now();
        if (now - Mic.lastStuckLog > 15000) {
          Mic.lastStuckLog = now;
          log('audio context is still ' + Mic.ctx.state + ' after ' + attempt +
              ' resume attempts [' + reason + '] — no microphone and no speaker');
          post({ type: 'contextstuck', state: Mic.ctx.state });
        }
        return;
      }
      var wait = RESUME_DELAYS[attempt];
      attempt++;
      setTimeout(function () {
        if (!Mic.ctx) { Mic.resuming = false; return; }
        try {
          var p = Mic.ctx.resume();
          // Swallowed on purpose: a rejection is "not yet", and a promise
          // that never settles must not be able to stall the ladder.
          if (p && p.catch) { p.catch(function () {}); }
        } catch (e) {}
        setTimeout(rung, RESUME_SETTLE);
      }, wait);
    }

    rung();
  }

  function watchContextState() {
    if (!Mic.ctx) { return; }
    try {
      Mic.ctx.onstatechange = function () {
        if (!Mic.ctx) { return; }
        log('audio context state → ' + Mic.ctx.state);
        post({ type: 'contextstate', state: Mic.ctx.state });
        if (Mic.ctx.state !== 'running') { resumeAudio('statechange'); }
      };
    } catch (e) {}
  }

  function buildScriptProcessor() {
    var node = Mic.ctx.createScriptProcessor(2048, 1, 1);
    node.onaudioprocess = function (ev) {
      var out = ev.outputBuffer.getChannelData(0);
      for (var i = 0; i < out.length; i++) {
        if (Mic.queue.length) {
          var head = Mic.queue[0];
          out[i] = head.d[head.i];
          head.i++;
          Mic.queued--;
          if (head.i >= head.d.length) { Mic.queue.shift(); }
        } else {
          out[i] = 0;
        }
      }
    };
    Mic.node = node;
    Mic.mode = 'scriptprocessor';
    return Promise.resolve();
  }

  function buildGraph() {
    if (Mic.building) { return Mic.building; }
    Mic.building = Promise.resolve().then(function () {
      var Ctor = window.AudioContext || window.webkitAudioContext;
      if (!Ctor) { throw new Error('no AudioContext'); }
      Mic.ctx = new Ctor();
      watchContextState();
      return Mic.ctx.resume();
    }).catch(function () {
      // A resume that rejects is survivable — the ladder, the heartbeat and
      // the first touch all get another go. A context that never got built
      // is not, and the next step says so.
    }).then(function () {
      if (!Mic.ctx) { throw new Error('no AudioContext'); }
      // A graph with nothing connected to ctx.destination is a graph the
      // system is free to stop rendering once the app is backgrounded.
      // A zero-gain source keeps it connected and costs nothing audible.
      try {
        var silence = Mic.ctx.createConstantSource();
        var gain = Mic.ctx.createGain();
        silence.offset.value = 0;
        gain.gain.value = 0;
        silence.connect(gain);
        gain.connect(Mic.ctx.destination);
        silence.start();
        Mic.keepAlive = silence;
      } catch (e) {
        log('keep-alive node unavailable: ' + e);
      }

      if (!Mic.ctx.audioWorklet) { return buildScriptProcessor(); }
      var url;
      try {
        url = URL.createObjectURL(new Blob([WORKLET_SOURCE], { type: 'text/javascript' }));
      } catch (e) {
        return buildScriptProcessor();
      }
      return Mic.ctx.audioWorklet.addModule(url).then(function () {
        Mic.node = new AudioWorkletNode(Mic.ctx, 'vori-mic', {
          numberOfInputs: 0,
          numberOfOutputs: 1,
          outputChannelCount: [1]
        });
        Mic.mode = 'worklet';
      }).catch(function (e) {
        log('AudioWorklet unavailable (' + e + ') — using ScriptProcessor');
        return buildScriptProcessor();
      });
    });
    return Mic.building;
  }

  function stream() {
    return buildGraph().then(function () {
      if (!Mic.node) { throw new Error('no microphone node'); }
      // A fresh destination per acquisition. micHold stops the track it was
      // given when it releases the microphone, and a stopped track never
      // comes back — but the node behind it is reusable.
      if (Mic.dest) {
        try { Mic.node.disconnect(Mic.dest); } catch (e) {}
        if (Mic.fallback) {
          try { Mic.fallback.source.disconnect(Mic.dest); } catch (e) {}
        }
      }
      Mic.dest = Mic.ctx.createMediaStreamDestination();
      (Mic.fallback ? Mic.fallback.source : Mic.node).connect(Mic.dest);
      Mic.queue = [];
      Mic.queued = 0;
      Mic.rsPos = 0;
      Mic.rsPrev = 0;
      resumeAudio('acquisition');
      post({ type: 'micstart', sampleRate: Mic.ctx.sampleRate, mode: Mic.mode });
      log('native microphone engaged (' + Mic.mode + ' @ ' + Mic.ctx.sampleRate + 'Hz)');
      return Mic.dest.stream;
    });
  }

  // ── the WebKit fallback, for real this time ────────────────────────
  //
  // The point of doing it this way is that the page keeps the very same
  // track. `Mic.dest` is what `getUserMedia` handed back and what micHold
  // put on the peer connection; swapping what is connected INTO it moves
  // the source of the audio without the page noticing, so no cooperation
  // from vori-web is needed and nothing has to renegotiate. WebKit capture
  // still mutes when the app backgrounds — that is the limitation this
  // whole app exists to route around — so this is a foreground-only
  // consolation prize, and it is labelled as one everywhere it is shown.
  function enterFallback() {
    Mic.deviceOnly = true;
    if (Mic.fallback) { post({ type: 'fallbackactive' }); return; }
    if (!originalGetUserMedia) {
      log('no getUserMedia to fall back to — there is no microphone at all');
      post({ type: 'fallbackfailed', message: 'no getUserMedia' });
      return;
    }
    if (!Mic.ctx || !Mic.dest) {
      // Nothing holds a bridged track yet, so there is nothing to switch
      // over; the next acquisition will go straight to WebKit.
      log('native capture unavailable — the next microphone request goes to WebKit');
      post({ type: 'fallbackpending' });
      return;
    }
    originalGetUserMedia({ audio: true }).then(function (deviceStream) {
      if (!Mic.deviceOnly) {
        // Native came back while we were asking. Let it go.
        try { deviceStream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) {}
        return;
      }
      var source = Mic.ctx.createMediaStreamSource(deviceStream);
      try { Mic.node.disconnect(Mic.dest); } catch (e) {}
      source.connect(Mic.dest);
      Mic.fallback = { stream: deviceStream, source: source };
      resumeAudio('fallback');
      log('now on WebKit\'s microphone — it works, and it will mute when the screen goes off');
      post({ type: 'fallbackactive' });
    }).catch(function (e) {
      log('WebKit capture refused too (' + e + ') — there is no microphone');
      post({ type: 'fallbackfailed', message: String(e) });
    });
  }

  function leaveFallback() {
    Mic.deviceOnly = false;
    if (!Mic.fallback) { return; }
    var was = Mic.fallback;
    Mic.fallback = null;
    try { was.source.disconnect(); } catch (e) {}
    try { was.stream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) {}
    if (Mic.node && Mic.dest) {
      try { Mic.node.connect(Mic.dest); } catch (e) {}
    }
    log('native capture is back — off WebKit\'s microphone again');
    post({ type: 'fallbackleft' });
  }

  function decode(b64) {
    var bin = atob(b64);
    var len = bin.length;
    var bytes = new Uint8Array(len);
    for (var i = 0; i < len; i++) { bytes[i] = bin.charCodeAt(i); }
    var samples = new Int16Array(bytes.buffer, 0, len >> 1);
    var out = new Float32Array(samples.length);
    for (var j = 0; j < samples.length; j++) { out[j] = samples[j] / 32768; }
    return out;
  }

  // Linear resampling, carrying the fractional read position and the last
  // sample across chunks so the joins are continuous. In practice both
  // clocks are the same hardware and ratio is 1, which short-circuits.
  function resample(inp, ratio) {
    if (ratio === 1) { return inp; }
    var p = Mic.rsPos;
    var room = Math.ceil((inp.length - p) / ratio) + 2;
    var out = new Float32Array(room);
    var n = 0;
    while (p + 1 < inp.length && n < room) {
      var i = Math.floor(p);
      var f = p - i;
      var a = i < 0 ? Mic.rsPrev : inp[i];
      var b = inp[i + 1];
      out[n] = a + (b - a) * f;
      n++;
      p += ratio;
    }
    Mic.rsPrev = inp[inp.length - 1];
    var carried = p - inp.length;
    Mic.rsPos = carried < -1 ? -1 : carried;
    return out.subarray(0, n);
  }

  function pcm(b64, rate) {
    if (!ENABLED || !Mic.ctx || !Mic.node) { return; }
    // While the page is on WebKit's microphone the node is disconnected;
    // counting frames it pushed into nothing would make the liveness check
    // in the app believe a dead path was healthy.
    if (Mic.fallback) { return; }
    var samples;
    try { samples = decode(b64); } catch (e) { return; }
    if (!samples.length) { return; }
    var frames = resample(samples, rate / Mic.ctx.sampleRate);
    if (!frames.length) { return; }
    Mic.pushed += frames.length;
    if (Mic.mode === 'worklet') {
      Mic.node.port.postMessage(frames);
    } else {
      // A backlog means the page stopped draining. Keeping a second of it
      // and dropping the rest is the only sane answer for a conversation.
      if (Mic.queued > Mic.ctx.sampleRate) {
        Mic.queue = [];
        Mic.queued = 0;
      }
      Mic.queue.push({ d: frames, i: 0 });
      Mic.queued += frames.length;
    }
  }

  // iOS will not start an AudioContext without a user gesture unless the
  // host app has cleared `mediaTypesRequiringUserActionForPlayback`, which
  // this one has. This is the insurance: the cold-open rejoin happens with
  // no tap behind it, and a suspended context renders nothing at all.
  function unlock() {
    resumeAudio('gesture');
  }
  if (window.addEventListener) {
    var gestures = ['touchend', 'click', 'keydown'];
    for (var g = 0; g < gestures.length; g++) {
      window.addEventListener(gestures[g], unlock, true);
    }
    // The app's foreground notification and the page learning it is visible
    // again are two different moments, and on a device the app's arrives
    // first — at which point WebKit is not yet willing to resume. This is
    // the second bite.
    window.addEventListener('visibilitychange', function () {
      if (!document.hidden) { resumeAudio('page visible'); }
    }, false);
    window.addEventListener('pageshow', function () { resumeAudio('pageshow'); }, false);
  }

  var md = navigator.mediaDevices;
  if (md && typeof md.getUserMedia === 'function') {
    originalGetUserMedia = md.getUserMedia.bind(md);
    md.getUserMedia = function (constraints) {
      var audioOnly = !!(constraints && constraints.audio && !constraints.video);
      if (!ENABLED || !audioOnly) { return originalGetUserMedia(constraints); }
      if (Mic.deviceOnly && !Mic.dest) {
        log('native capture is unavailable — this request goes to WebKit');
        post({ type: 'fallbackactive' });
        return originalGetUserMedia(constraints);
      }
      return stream().catch(function (e) {
        log('native microphone failed (' + e + ') — falling back to WebKit capture');
        post({ type: 'micfallback' });
        return originalGetUserMedia(constraints);
      });
    };
    log('getUserMedia bridged');
  } else {
    log('no navigator.mediaDevices — the bridge is inactive');
  }

  window.__voriNative = {
    pcm: pcm,
    resumeAudio: function (reason) { resumeAudio(reason || 'app'); },
    useDeviceMic: function (on) { if (on) { enterFallback(); } else { leaveFallback(); } },
    setEnabled: function (on) {
      ENABLED = !!on;
      log('native microphone ' + (ENABLED ? 'enabled' : 'disabled') + ' — takes effect on the next connect');
    },
    setMuted: function (muted) {
      try {
        window.dispatchEvent(new CustomEvent('vori-native-mute', { detail: { muted: !!muted } }));
      } catch (e) {}
    },
    status: function () {
      return {
        mode: Mic.mode,
        pushed: Mic.pushed,
        rate: Mic.ctx ? Mic.ctx.sampleRate : 0,
        state: Mic.ctx ? Mic.ctx.state : 'none',
        fallback: !!Mic.fallback
      };
    }
  };

  setInterval(function () {
    var credential = null;
    try { credential = window.localStorage.getItem('vori.credential'); } catch (e) {}
    // The in-page backstop. The app asks for a resume on the events it can
    // see — interruption end, foreground — but it cannot see everything,
    // and an interrupted context is the one state that must never be
    // allowed to persist unattended.
    if (Mic.ctx && Mic.ctx.state !== 'running' && Mic.dest) { resumeAudio('heartbeat'); }
    post({
      type: 'heartbeat',
      mode: Mic.mode,
      pushed: Mic.pushed,
      contextState: Mic.ctx ? Mic.ctx.state : 'none',
      fallback: !!Mic.fallback,
      paired: !!credential,
      hidden: !!document.hidden
    });
  }, 1000);
})();
"""#
    }
}
