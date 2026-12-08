import AVFoundation
import Foundation
import WebKit

/// The native half of the microphone.
///
/// `AVAudioEngine` captures with the app's own audio session, which the
/// `audio` background mode keeps running once the screen is off — unlike
/// WKWebView's capture, which iOS mutes on the way to the background. Each
/// tap buffer becomes little-endian 16-bit mono, base64, and a one-line
/// `evaluateJavaScript` call into the bridge installed by
/// `NativeMicScript`.
///
/// Nothing here decides whether the bridge is in use. The page asks, by
/// posting `micstart` when its shimmed `getUserMedia` is called, and
/// `SessionViewController` starts this in response.
///
/// Everything in here runs on the main thread. Audio buffers arrive on the
/// render thread and hop to main in `handle`; route and interruption
/// notifications are put on main by `AudioSessionController` before they
/// reach us. A web view may only be touched from main, and half of this
/// class touches one.
final class MicBridge {

    /// The engine is disposable. Every stop throws it away and the next
    /// start builds on a fresh one, because the alternative — detaching
    /// nodes from a graph a Bluetooth route change has just reconfigured —
    /// is what aborts the app on a Bluetooth headset connect
    /// (`AVAudioEngineGraph::RemoveNode` raising inside
    /// `detachNode:`, from `stopEngine`). Freeing an engine with its nodes
    /// still attached is safe; mutating its graph mid-reconfiguration is not.
    private(set) var engine: AVAudioEngine
    private let makeEngine: () -> AVAudioEngine
    private var configurationObserver: NSObjectProtocol?
    private weak var webView: WKWebView?
    private var tapped = false
    private var silentPlayer: AVAudioPlayerNode?

    private(set) var isRunning = false
    private(set) var voiceProcessing = false
    /// The page asked for a microphone and has not released it. The old code
    /// gated `restart()` on `isRunning`, which meant that once capture died
    /// nothing could ever bring it back — the one state from which recovery
    /// mattered most was the one state recovery refused to run in.
    private(set) var wantsCapture = false
    /// Set when the retry ladder is exhausted. The difference between "not
    /// started yet" and "we gave up", which the indicator needs and the old
    /// code did not keep.
    private(set) var gaveUp = false
    /// The page is on WebKit's own capture because ours is unavailable.
    private(set) var usingDeviceFallback = false
    /// Buffers handed to the page since launch. The number the controls
    /// sheet shows, and the one that answers "did the microphone survive
    /// the lock screen" after a commute.
    private(set) var buffersDelivered = 0
    private(set) var captureRate: Double = 0

    /// Mean square of every sample captured since `resetLevel()`, and the
    /// count behind it. Written on the render thread, read on main — both
    /// through `levelLock`, because a torn `Double` is a measurement that
    /// silently lies.
    ///
    /// Only the route probe reads this. The phone's own microphone hears its
    /// own loudspeaker loudly and its own earpiece barely at all, so a tone
    /// played through a known route and measured here is the one witness in
    /// the building that reports the PHYSICAL output rather than what
    /// `AVAudioSession` says it intends. See `RouteProbe`.
    private var levelSum: Double = 0
    private var levelCount = 0
    private let levelLock = NSLock()

    /// Voice processing engages Apple's AUVoiceIO — an echo canceller that
    /// deliberately removes the phone's own output from the captured signal,
    /// which is exactly the signal the probe's acoustic measurement is
    /// trying to read. True everywhere but there.
    var preferVoiceProcessing = true

    /// Silence is sent rather than nothing: a track that goes quiet is a
    /// muted microphone, a track that stops arriving is a dead one, and the
    /// page is entitled to tell them apart.
    var isMuted = false

    /// Called when capture is rebuilt, so the liveness monitor does not
    /// judge the new engine on the old one's frozen counters.
    var onRebuilt: (() -> Void)?

    /// `AVAudioSessionErrorCodeCannotInterruptOthers`. It fires while some
    /// other non-mixable session — very often the one we are ourselves in
    /// the middle of tearing down — still holds the input. It is transient,
    /// and one sighting of it ended capture for the rest of
    /// the session because the code treated it as a verdict.
    private static let cannotInterruptOthers = 560557684

    /// Three attempts over roughly two seconds. Long enough for a teardown
    /// elsewhere to finish, short enough that a genuinely missing microphone
    /// is reported while the phone is still in the user's hand.
    private static let retryDelays: [TimeInterval] = [0.4, 1.2]

    /// How long to wait before each successive rebuild that did not stick.
    ///
    /// The first entry is the plain debounce, against two sources asking in
    /// the same moment (a route change and a foreground return). The rest are
    /// a backoff, and they exist because a rebuild loop is worse than a
    /// pause: measured on an iPhone 13, a liveness check firing
    /// every two seconds rebuilt capture every three and a half seconds for
    /// half a minute, and *each* teardown interrupted the page's
    /// `AudioContext` — so the repair was itself producing the condition it
    /// was repairing. Each teardown is also a chance not to get the engine
    /// back at all, which is how that run ended.
    private static let rebuildBackoff: [TimeInterval] = [0.3, 2, 5, 10, 20]

    private var consecutiveRebuilds = 0
    private var pendingRebuild: DispatchWorkItem?
    private var pendingRetry: DispatchWorkItem?

    /// `makeEngine` is a seam for the tests, which hand in an engine that
    /// records or raises. The app uses the default.
    init(makeEngine: @escaping () -> AVAudioEngine = { AVAudioEngine() }) {
        self.makeEngine = makeEngine
        self.engine = makeEngine()
        observeConfiguration(of: engine)
    }

    deinit {
        if let observer = configurationObserver {
            NotificationCenter.default.removeObserver(observer)
        }
    }

    var rebuildPending: Bool { pendingRebuild != nil }

    // MARK: - the page's requests

    /// The page called `getUserMedia`.
    func start(webView: WKWebView) {
        self.webView = webView
        wantsCapture = true
        guard !isRunning else { return }
        attemptStart(attempt: 1)
    }

    /// The page released the microphone, or the screen is going away. This
    /// is the only thing that clears `wantsCapture`; everything else that
    /// stops the engine intends to start it again.
    func release() {
        wantsCapture = false
        pendingRebuild?.cancel()
        pendingRebuild = nil
        pendingRetry?.cancel()
        pendingRetry = nil
        gaveUp = false
        consecutiveRebuilds = 0
        stopEngine(announce: true)
    }

    /// The gentle repair, and the one to try first when the counter freezes.
    ///
    /// An engine that stopped but still has its tap installed can usually
    /// just be started again. Tearing it down instead — removing the tap,
    /// toggling voice processing, rebuilding — is what fails with
    /// `avfaudio error 2003329396` in the background and leaves the app with
    /// no microphone at all. Returns false when only a rebuild will do,
    /// which includes the case of an engine that claims to be running and is
    /// delivering nothing.
    @discardableResult
    func nudge(reason: String) -> Bool {
        guard wantsCapture, tapped, !engine.isRunning else { return false }
        AudioSessionController.shared.ensureActive()
        AudioSessionController.shared.beginSelfInflictedChange()
        do {
            // Starting a graph a configuration change left behind can raise
            // as well as throw.
            var startError: Error?
            let engine = self.engine
            try ObjCExceptionCatcher.run {
                do { try engine.start() } catch { startError = error }
            }
            if let startError = startError { throw startError }
            isRunning = true
            gaveUp = false
            Diagnostics.log("capture nudged back without a rebuild (\(reason))")
            onRebuilt?()
            return true
        } catch {
            Diagnostics.log("nudge failed (\(reason)): \(error.localizedDescription)")
            return false
        }
    }

    /// Ask for a rebuild. Debounced, backed off, and safe to call from
    /// anywhere that suspects capture is dead — a route change, a foreground
    /// return, the liveness monitor. It does not require the engine to be
    /// running, because the interesting case is that it is not.
    func requestRestart(reason: String) {
        guard wantsCapture else { return }
        // One already on its way is enough. Cancelling and rescheduling
        // would coalesce correctly at a fixed delay and starve completely
        // under a growing one — a caller asking every three seconds would
        // push a twenty-second rebuild out forever.
        guard pendingRebuild == nil else { return }
        let delay = Self.rebuildBackoff[min(consecutiveRebuilds, Self.rebuildBackoff.count - 1)]
        consecutiveRebuilds += 1
        let work = DispatchWorkItem { [weak self] in
            guard let self = self, self.wantsCapture else { return }
            self.pendingRebuild = nil
            Diagnostics.log("rebuilding native capture (\(reason))")
            self.pendingRetry?.cancel()
            self.pendingRetry = nil
            self.gaveUp = false
            self.stopEngine(announce: false)
            self.attemptStart(attempt: 1)
        }
        pendingRebuild = work
        if delay > Self.rebuildBackoff[0] {
            Diagnostics.log("rebuild \(consecutiveRebuilds) in a row — backing off \(delay)s before trying again")
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    // MARK: - the probe's test signal

    /// A repeating sweep, played out of this engine, for the acoustic
    /// measurements. Nil in every shipping path, and nothing is attached
    /// until it is set.
    ///
    /// It started life in the page — a WebRTC loopback feeding an `<audio>`
    /// element, which is exactly how the real app's replies arrive, and
    /// therefore the faithful place to generate it from. It had to move here
    /// because it does not survive the experiment: measured,
    /// after the matrix had changed the audio session a dozen times, the
    /// page's `AudioContext` reported `state=running` while `currentTime`
    /// stayed frozen at 0.75 s and the media element had been paused by
    /// something that never told it so. The instrument cannot be the thing
    /// most sensitive to the treatment being applied.
    ///
    /// The cost of moving it is named rather than hidden: a signal rendered
    /// by *our* engine reaches AUVoiceIO's echo-reference path more directly
    /// than one rendered by WebKit in another process, so an echo-suppression
    /// figure measured this way is the canceller's best case and not the
    /// app's. Loudness is unaffected — the speaker is the same speaker and
    /// the volume scale is the same scale — and loudness is what the mode
    /// question turns on.
    private var probeTone: AVAudioPCMBuffer?
    /// Replaced with the engine: a node attached to a discarded engine
    /// cannot be attached to its successor.
    private var probePlayer = AVAudioPlayerNode()
    private var probeToneOn = false

    /// 300 ms sweeping 300 Hz → 3800 Hz, then 100 ms of silence, looped.
    ///
    /// Not a steady tone, and the reason matters: AUVoiceIO does noise
    /// suppression as well as echo cancellation, and a stationary sine is
    /// precisely what a noise suppressor is built to remove. Measuring the
    /// canceller with a signal the suppressor eats would report a suppression
    /// figure that has very little to do with echo. A sweep is non-stationary
    /// so the suppressor cannot learn it, and broadband so the canceller is
    /// scored across the band rather than at one lucky frequency.
    func probeInstallTone(sampleRate: Double) {
        let sweep = Int(sampleRate * 0.3)
        let total = Int(sampleRate * 0.4)
        guard let format = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 1),
              let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(total)),
              let data = buffer.floatChannelData?[0] else {
            Diagnostics.log("[matrix] could not build the test signal")
            return
        }
        buffer.frameLength = AVAudioFrameCount(total)
        var phase = 0.0
        let edge = Int(sampleRate * 0.005)
        for i in 0..<total {
            guard i < sweep else { data[i] = 0; continue }
            let f = 300 + (3800 - 300) * (Double(i) / Double(sweep))
            phase += 2 * Double.pi * f / sampleRate
            // A short raised edge at each end, so the loop point is not a
            // click — a click is broadband energy landing in a measurement
            // window, which is the one thing this signal must not produce by
            // accident.
            var envelope = 1.0
            if i < edge { envelope = Double(i) / Double(edge) }
            else if i > sweep - edge { envelope = Double(sweep - i) / Double(edge) }
            data[i] = Float(sin(phase) * 0.6 * envelope)
        }
        probeTone = buffer
        Diagnostics.log("[matrix] test signal built: \(total) frames at \(Int(sampleRate)) Hz")
    }

    /// Gated by the player's volume rather than by stopping it, so the loop
    /// never restarts and no measurement window contains a transient.
    func probeSetTone(_ on: Bool) {
        probeToneOn = on
        probePlayer.volume = on ? 1 : 0
    }

    /// Wires the player into a freshly started engine. Called from
    /// `startEngine`, because every `probeRestart` tears the graph down and
    /// the signal has to come back with it.
    private func probeReattachTone() {
        guard let buffer = probeTone else { return }
        // Check where the node is actually attached rather than a flag that
        // only remembers whether we once attached it ourselves.
        // `connect(_:to:)` raises when the node is not in the graph; this
        // runs inside `startEngine`'s exception catcher regardless.
        if probePlayer.engine !== engine {
            engine.attach(probePlayer)
        }
        engine.connect(probePlayer, to: engine.mainMixerNode, format: buffer.format)
        probePlayer.volume = probeToneOn ? 1 : 0
    }

    /// `AVAudioPlayerNode.play()` needs a running engine, so scheduling and
    /// starting cannot happen in the same breath as connecting.
    private func probeStartTone() {
        guard let buffer = probeTone, probePlayer.engine === engine else { return }
        probePlayer.scheduleBuffer(buffer, at: nil, options: [.loops], completionHandler: nil)
        probePlayer.play()
    }

    /// Rebuild capture right now with voice processing forced one way or the
    /// other, bypassing the retry ladder and the backoff.
    ///
    /// Probe-only, and it exists because echo cancellation cannot be measured
    /// any other way. `setVoiceProcessingEnabled` may only be called on a
    /// stopped engine, so the canceller can only be A/B'd by tearing the
    /// engine down and building it again — which every shipping path is
    /// deliberately, carefully reluctant to do. The measurement is
    /// `level(voice processing off) − level(voice processing on)` with the
    /// same signal coming out of the same speaker, and the off leg is the
    /// reference the on leg is scored against.
    @discardableResult
    func probeRestart(voiceProcessing: Bool) -> Bool {
        preferVoiceProcessing = voiceProcessing
        stopEngine(announce: false)
        AudioSessionController.shared.ensureActive()
        AudioSessionController.shared.beginSelfInflictedChange()
        let ok = startEngine(voiceProcessing: voiceProcessing)
        if !ok {
            Diagnostics.log("[matrix] capture would not start with voice processing \(voiceProcessing ? "ON" : "OFF")")
        }
        return ok
    }

    /// Capture has been genuinely healthy, so the next fault starts from the
    /// short end of the backoff again. Only a spell of real delivery clears
    /// it — a rebuild that merely reported success does not, because that is
    /// exactly what the loop was doing.
    func noteHealthy() {
        consecutiveRebuilds = 0
    }

    // MARK: - engine

    private func attemptStart(attempt: Int) {
        AudioSessionController.shared.ensureActive()
        AudioSessionController.shared.beginSelfInflictedChange()

        if startEngine(voiceProcessing: preferVoiceProcessing) { return captureStarted() }
        // Only a *downgrade* is worth retrying immediately. With voice
        // processing already off there is no second configuration to try,
        // so that case falls straight through to the ladder below.
        if preferVoiceProcessing {
            Diagnostics.log("retrying capture with voice processing off")
            if startEngine(voiceProcessing: false) { return captureStarted() }
        }

        let remaining = Self.retryDelays.count
        guard attempt <= remaining else { return captureUnavailable(attempts: attempt) }
        let delay = Self.retryDelays[attempt - 1]
        Diagnostics.log("capture start failed (attempt \(attempt) of \(remaining + 1)) — retrying in \(delay)s")
        let work = DispatchWorkItem { [weak self] in
            guard let self = self, self.wantsCapture, !self.isRunning else { return }
            self.pendingRetry = nil
            // A start that failed with CannotInterruptOthers failed because
            // something still held the input. Our own session is the most
            // likely candidate, so put it back before trying again.
            AudioSessionController.shared.activate()
            self.attemptStart(attempt: attempt + 1)
        }
        pendingRetry = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    private func captureStarted() {
        gaveUp = false
        AudioSessionController.shared.beginSelfInflictedChange()
        if usingDeviceFallback {
            usingDeviceFallback = false
            tellPage("window.__voriNative && window.__voriNative.useDeviceMic(false);")
        }
        onRebuilt?()
    }

    /// Set by `SessionViewController` from the lifecycle notifications.
    /// WebKit's capture is muted in the background, which is the entire
    /// reason this bridge exists — so offering it as a fallback there would
    /// be the same empty claim this change was written to remove.
    var appIsForeground = true

    private func captureUnavailable(attempts: Int) {
        gaveUp = true
        guard appIsForeground else {
            Diagnostics.log("native capture unavailable after \(attempts) attempts — and WebKit's microphone is muted in the background, so there is nothing to hand it to; trying again on the way back")
            return
        }
        Diagnostics.log("native capture unavailable after \(attempts) attempts — asking the page to use WebKit's microphone")
        // The old code logged that the page "falls back to WebKit's
        // microphone" and then did nothing whatsoever to bring that about;
        // the page carried on holding a silent bridged track and its frame
        // counter never moved again. Now the page is actually told, and it
        // reports back what really happened — `fallbackactive`,
        // `fallbackpending` or `fallbackfailed` — which is what gets logged.
        tellPage("window.__voriNative && window.__voriNative.useDeviceMic(true);")
    }

    /// Recorded by `SessionViewController` when the page answers
    /// `useDeviceMic(true)`, so the indicator can tell "on WebKit's mic,
    /// which dies with the screen" from "no microphone at all".
    func noteDeviceFallback(active: Bool) {
        usingDeviceFallback = active
    }

    func stopEngine(announce: Bool) {
        AudioSessionController.shared.beginSelfInflictedChange()
        discardEngine()
        guard isRunning else { return }
        isRunning = false
        if announce { Diagnostics.log("native capture stopped") }
    }

    /// Stop the engine, take the tap off, and throw the engine away — in
    /// that order, and with no `detach` anywhere.
    ///
    /// The detach is what crashed. A route change to Bluetooth HFP changes
    /// the hardware rate and the voice-processing layout; AVAudioEngine
    /// stops itself and keeps a graph wired for the old format, and
    /// `detachNode:` on that graph raised an NSException in
    /// `AVAudioEngineGraph::RemoveNode` even with the node still attached —
    /// which is why the `player.engine === engine` guard never
    /// helped. Nothing here mutates the graph any more; the nodes go down
    /// with the engine that owns them. Stop and removeTap run inside the
    /// exception catcher anyway, so a raise there is a log line, not an
    /// abort.
    private func discardEngine() {
        let old = engine
        let wasTapped = tapped
        do {
            try ObjCExceptionCatcher.run {
                old.stop()
                if wasTapped { old.inputNode.removeTap(onBus: 0) }
            }
        } catch {
            Diagnostics.log("audio engine teardown raised — discarding it regardless: \(error.localizedDescription)")
        }
        tapped = false
        silentPlayer = nil
        engine = makeEngine()
        probePlayer = AVAudioPlayerNode()
        observeConfiguration(of: engine)
    }

    /// AVAudioEngine posts this when the hardware's rate or channel count
    /// changes under it — a Bluetooth headset arriving or leaving — having
    /// already stopped itself. `AudioSessionController` files route changes
    /// that land inside its quiet window as ours and does not rebuild for
    /// them; this catches the ones among those that broke the engine.
    private func observeConfiguration(of engine: AVAudioEngine) {
        if let observer = configurationObserver {
            NotificationCenter.default.removeObserver(observer)
        }
        configurationObserver = NotificationCenter.default.addObserver(
            forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main
        ) { [weak self, weak engine] _ in
            guard let self = self, let engine = engine else { return }
            self.engineConfigurationChanged(engine)
        }
    }

    func engineConfigurationChanged(_ changed: AVAudioEngine) {
        // A discarded engine's late notice is about a graph nobody holds.
        guard changed === engine, wantsCapture else { return }
        // Only a change that actually stopped a capture we believe is
        // running. Enabling voice processing on a fresh engine can post one
        // of these during our own start; by the time it reaches main the
        // engine is running, and rebuilding for it would be a loop.
        guard isRunning, !engine.isRunning else { return }
        Diagnostics.log("audio engine configuration changed and the engine stopped — rebuilding")
        requestRestart(reason: "engine configuration changed")
    }

    /// AUVoiceIO ducks "other audio" — anything not rendered by our own
    /// engine — by default, and the remote reply is other audio from its
    /// point of view: it plays out of WebKit, in another process. That
    /// duck was never configured, and never measured either, because every
    /// prior loudness test used a tone rendered by this same engine, which
    /// is exactly the audio VPIO does not duck., fix 1.
    ///
    /// iOS 17+ only; the deployment target is 16.4, hence the guard. Below
    /// 17 the system default ducking still applies and there is no API to
    /// turn it off.
    private func disableOtherAudioDucking(on input: AVAudioInputNode) {
        guard #available(iOS 17.0, *) else { return }
        input.voiceProcessingOtherAudioDuckingConfiguration =
            .init(enableAdvancedDucking: false, duckingLevel: .min)
        Diagnostics.log("voice processing: other-audio ducking disabled (enableAdvancedDucking=false, duckingLevel=min)")
    }

    func startEngine(voiceProcessing wanted: Bool) -> Bool {
        // Every path here arrives with a fresh engine — `stopEngine` and a
        // failed attempt both discard theirs. Anything else is a caller this
        // was not written for, and gets the same treatment.
        if tapped || silentPlayer != nil || engine.isRunning { discardEngine() }

        // Every graph mutation runs inside the exception catcher. A route
        // can change between any two of these lines, and AVAudioEngine
        // answers a mutation on a stale graph by raising, not by throwing.
        var format: AVAudioFormat?
        do {
            try ObjCExceptionCatcher.run { format = self.buildGraph(voiceProcessing: wanted) }
        } catch {
            Diagnostics.log("audio graph raised while building (voice processing \(wanted ? "on" : "off")): \(error.localizedDescription) — discarding the engine")
            discardEngine()
            return false
        }
        guard let format = format else {
            discardEngine()
            return false
        }

        var startError: Error?
        do {
            let engine = self.engine
            try ObjCExceptionCatcher.run {
                do { try engine.start() } catch { startError = error }
            }
        } catch {
            startError = error
        }
        if let error = startError {
            let code = (error as NSError).code
            let transient = code == Self.cannotInterruptOthers ? " — transient, another session still holds the input" : ""
            Diagnostics.log("audio engine failed to start (voice processing \(wanted ? "on" : "off")): \(error.localizedDescription)\(transient)")
            // The player attached above stays in the failed graph and goes
            // down with it — no detach, for the reason `discardEngine` gives.
            discardEngine()
            return false
        }

        do {
            try ObjCExceptionCatcher.run { self.probeStartTone() }
        } catch {
            Diagnostics.log("[matrix] test signal would not start: \(error.localizedDescription)")
        }

        captureRate = format.sampleRate
        isRunning = true
        Diagnostics.log("native capture running — \(Int(format.sampleRate)) Hz, \(format.channelCount) ch, voice processing \(wanted ? "on" : "off")")
        return true
    }

    /// Voice processing, tap, mixer, silent player — everything up to
    /// `engine.start()`. Returns the capture format, or nil after logging
    /// why the route cannot be built on yet. Runs inside the exception
    /// catcher, so it may raise.
    private func buildGraph(voiceProcessing wanted: Bool) -> AVAudioFormat? {
        let input = engine.inputNode

        do {
            try input.setVoiceProcessingEnabled(wanted)
            voiceProcessing = wanted
        } catch {
            if wanted {
                Diagnostics.log("voice processing unavailable: \(error.localizedDescription)")
                return nil
            }
            voiceProcessing = false
        }

        if wanted { disableOtherAudioDucking(on: input) }

        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
            Diagnostics.log("input format not ready (\(format.sampleRate) Hz, \(format.channelCount) ch)")
            return nil
        }

        // The same question asked of the other end of the graph, and it has
        // to be asked here rather than beside the connect below.
        // `engine.mainMixerNode` is lazy, and the `engine.connect` further
        // down is the only shipping touch of it — so that access is what
        // instantiates the mixer, which makes AVAudioEngine query the output
        // hardware format and wire the mixer to the output node. Mid route
        // change that format can legitimately still read 0 Hz / 0 ch, and
        // AVFoundation answers a bad one with an ObjC exception. The
        // catcher would now turn that into a failed attempt, but checking
        // first keeps the log honest about why. A zero output format is a fact
        // about the route, not about whether this particular attempt needs
        // the mixer, so it fails the attempt the way a zero input format
        // does. Failing the voice-processing-off attempt too is the point:
        // that one never touches the mixer, so guarding only the `wanted`
        // branch would let `attemptStart`'s immediate downgrade succeed on
        // an unsettled route, losing the echo canceller and never reaching
        // the retry ladder — which is the actual cure.
        let outputFormat = engine.outputNode.outputFormat(forBus: 0)
        guard outputFormat.sampleRate > 0, outputFormat.channelCount > 0 else {
            Diagnostics.log("output format not ready (\(outputFormat.sampleRate) Hz, \(outputFormat.channelCount) ch)")
            return nil
        }

        input.installTap(onBus: 0, bufferSize: 2048, format: format) { [weak self] buffer, _ in
            self?.handle(buffer)
        }
        tapped = true

        // Before `prepare`, so the mixer is pulled into the graph and the
        // engine starts with an output to render. A no-op unless the probe
        // has installed a test signal.
        probeReattachTone()

        engine.prepare()

        if wanted {
            let player = AVAudioPlayerNode()
            engine.attach(player)
            engine.connect(player, to: engine.mainMixerNode, format: nil)
            silentPlayer = player
        }
        return format
    }

    private func handle(_ buffer: AVAudioPCMBuffer) {
        let frames = Int(buffer.frameLength)
        guard frames > 0, let channels = buffer.floatChannelData else { return }

        var pcm = [Int16](repeating: 0, count: frames)
        var square: Double = 0
        if !isMuted {
            let source = channels[0]
            for index in 0..<frames {
                var sample = source[index]
                if !sample.isFinite { sample = 0 }
                if sample > 1 { sample = 1 } else if sample < -1 { sample = -1 }
                pcm[index] = Int16(sample * 32767)
                square += Double(sample) * Double(sample)
            }
        }
        levelLock.lock()
        levelSum += square
        levelCount += frames
        levelLock.unlock()
        let encoded = pcm.withUnsafeBufferPointer { Data(buffer: $0).base64EncodedString() }
        let rate = Int(buffer.format.sampleRate.rounded())
        DispatchQueue.main.async { [weak self] in
            self?.deliver(encoded, rate: rate)
        }
    }

    /// dBFS of everything captured since the last call, and starts a fresh
    /// window. `-120` when nothing was captured at all, which is a different
    /// fact from silence and must not be confused with it.
    func takeLevelDBFS() -> Double {
        levelLock.lock()
        let sum = levelSum
        let count = levelCount
        levelSum = 0
        levelCount = 0
        levelLock.unlock()
        guard count > 0 else { return -120 }
        let rms = (sum / Double(count)).squareRoot()
        guard rms > 0 else { return -120 }
        return 20 * log10(rms)
    }

    private func deliver(_ encoded: String, rate: Int) {
        guard let webView = webView else { return }
        buffersDelivered += 1
        // base64 is [A-Za-z0-9+/=] only, so single quotes need no escaping.
        let script = "window.__voriNative && window.__voriNative.pcm('\(encoded)',\(rate));"
        webView.evaluateJavaScript(script, completionHandler: nil)
    }

    private func tellPage(_ script: String) {
        webView?.evaluateJavaScript(script, completionHandler: nil)
    }
}

#if DEBUG
extension MicBridge {
    /// Puts the bridge in the state a live voice-processed capture leaves it
    /// in — page wants the mic, engine believed running, silent player in
    /// the graph — without touching audio hardware, which the simulator
    /// cannot be relied on to have.
    func testAdoptLiveCapture(silentPlayer player: AVAudioPlayerNode?) {
        wantsCapture = true
        isRunning = true
        silentPlayer = player
    }
}
#endif
