import AVFoundation
import Foundation

/// The app's one audio session.
///
/// This is what keeps the process scheduled once the screen goes off: the
/// `audio` background mode in Info.plist is only a permission, and an app
/// that holds it without an ACTIVE session is suspended like any other. The
/// session is therefore activated when the session screen appears and
/// deactivated when it goes away, and nothing else in the app touches
/// `AVAudioSession`.
///
/// `.videoChat` rather than `.default` because this is a conversation: it
/// keeps the route pointed at a headset when one is present and is a mode
/// the system's own ducking and interruption rules are written for.
/// `.mixWithOthers` alongside it is the single most important line in this
/// file — see `options`.
///
/// `.videoChat` rather than `.voiceChat`, and the original reason was wrong.
///
/// It used to say here that `.voiceChat` caps output level below `.videoChat`.
/// Measured on the phone, at maximum volume, twice: the two
/// produce the **same** output level to within 0.1 dB. The claim was never tested.
///
/// The real reason to prefer `.videoChat` is that it is the only mode this
/// app can actually keep. `AVAudioInputNode.setVoiceProcessingEnabled(true)`
/// — which `MicBridge` calls on every capture start — **rewrites the session
/// mode to `.voiceChat` whenever the mode is not already a call mode**, and
/// strips category options while it is there: `.allowBluetoothA2DP` does not
/// survive, and the output port override is discarded. Set `.default` or
/// `.spokenAudio` and the app wears it for about a second, until the page
/// calls `getUserMedia`; it then wakes up in `.voiceChat` with the car-audio
/// fix below undone. `.videoChat` is already a call mode, so the rewrite has
/// nothing to do and every option comes through intact. Six configurations,
/// two runs, same result both times — §2 of that note.
///
/// The cost of that is the one the earpiece/volume investigation went looking
/// for and found unavoidable: any session using Apple's echo canceller is a
/// call session, and a call session is on the **PhoneCall volume scale**,
/// which on this phone is already pinned at maximum. There is no session
/// configuration with more headroom. Making vori louder has to happen before
/// the sound reaches the speaker, not here.
///
/// ## The feedback loop this class exists to break
///
/// Restarting `AVAudioEngine` reconfigures the route, and reconfiguring the
/// route posts `routeChangeNotification`. Answering that notification with
/// another rebuild is therefore a loop, and it ran: six to
/// eight stop/start cycles inside one second, twice, each cycle interrupting
/// the WKWebView's own audio session until the page's `AudioContext` was
/// stuck in `interrupted` and the engine died with
/// `AVAudioSessionErrorCodeCannotInterruptOthers`. Two rules stop it, and
/// both live here because this is where the notification lands:
///
/// 1. **Ours does not count.** A route change inside `selfInflictedWindow`
///    of one of our own audio changes is that change's echo, and is logged
///    rather than acted on.
/// 2. **One rebuild per burst.** Route changes that do count are gathered
///    for `coalesceWindow` — `deviceCoalesceWindow` if a device appeared or
///    disappeared, which takes longer to finish moving — and produce a
///    single `onRouteChange`.
///
/// Rule 1 can in principle swallow real news — earphones pulled out during
/// a rebuild. That is deliberate and it is safe because it is not the only
/// net: `CaptureMonitor` notices a capture that is not delivering within a
/// couple of seconds and rebuilds anyway. Suppression here is allowed to be
/// blunt precisely because liveness is watching behind it.
final class AudioSessionController {

    static let shared = AudioSessionController()

    /// Fired after a phone call (or Siri, or another app) ends its
    /// interruption. The capture graph has to be rebuilt at that point —
    /// an interrupted `AVAudioEngine` does not restart itself.
    var onInterruptionEnded: (() -> Void)?
    /// Fired when earphones are unplugged, a car connects, Bluetooth drops.
    /// Carries the coalesced reasons, for the log.
    var onRouteChange: ((String) -> Void)?

    private(set) var isActive = false

    /// How long after one of our own audio changes a route change is read as
    /// that change's echo. An engine restart's notifications land within a
    /// few hundred milliseconds; the retry ladder in `MicBridge` can take
    /// most of two seconds, and each attempt refreshes this.
    private let selfInflictedWindow: TimeInterval = 1.2
    /// How long a burst of genuine route changes is gathered before one
    /// rebuild is asked for.
    private let coalesceWindow: TimeInterval = 0.4
    /// The same, for a device appearing or disappearing. Longer, because
    /// those are the changes that take time to finish: AirPods' HFP
    /// negotiation runs one to three seconds, and at 0.4 s here plus
    /// `MicBridge`'s 0.3 s debounce the rebuild lands ≈ 0.7 s in — squarely
    /// inside it, on a route whose formats are not settled yet. Waiting
    /// also keeps the *settling* notification out of the 1.2 s
    /// self-inflicted window, where it would have been read as our echo.
    /// The cost is a second more deafness, and `CaptureMonitor` is the net
    /// under exactly that — see the note on rule 1 above.
    private let deviceCoalesceWindow: TimeInterval = 1.5

    private var quietUntil = Date.distantPast
    private var pendingRebuild: DispatchWorkItem?
    private var pendingReasons: [String] = []
    /// The longest window any reason in the current burst asked for. A burst
    /// that contains a device change waits the device change out, even if a
    /// cheaper reason is what re-armed the timer last. The decision itself
    /// lives in `RebuildWindow` — see `Sources/RouteCoalescing.swift` — so it
    /// can be tested without the iOS SDK.
    private var pendingWindow = RebuildWindow()
    private var lastRoute = ""
    /// The route probe's 1 Hz watch — see `startRouteWatch`. Nil in a normal
    /// session.
    private var routeWatch: Timer?
    private var lastSnapshot = ""

    private init() {
        let center = NotificationCenter.default
        center.addObserver(self,
                           selector: #selector(handleInterruption(_:)),
                           name: AVAudioSession.interruptionNotification,
                           object: nil)
        center.addObserver(self,
                           selector: #selector(handleRouteChange(_:)),
                           name: AVAudioSession.routeChangeNotification,
                           object: nil)
        center.addObserver(self,
                           selector: #selector(handleMediaServicesReset(_:)),
                           name: AVAudioSession.mediaServicesWereResetNotification,
                           object: nil)
    }

    // MARK: - the session

    func activate() {
        onMain {
            self.logSnapshot("before activate")
            self.beginSelfInflictedChange()
            let session = AVAudioSession.sharedInstance()
            do {
                // Setting a category that is already set still posts a
                // category-change route notification, and every one of those
                // is a chance to restart the loop. Skip the ones that would
                // change nothing.
                if session.category != .playAndRecord
                    || session.mode != .videoChat
                    || session.categoryOptions != Self.options {
                    try session.setCategory(.playAndRecord, mode: .videoChat, options: Self.options)
                }
                try session.setActive(true, options: [])
                self.isActive = true
                // A success is what clears the backoff — an attempt is not.
                self.recoveryAttempts = 0
                self.logSnapshot("after setActive, before speaker override")
                self.routeToSpeakerIfNoHeadset()
                self.lastRoute = self.routeDescription()
                Diagnostics.log("audio session active — route: \(self.lastRoute)")
                self.logSnapshot("after activate")
            } catch {
                self.isActive = false
                Diagnostics.log("audio session failed to activate: \(error.localizedDescription)")
            }
        }
    }

    /// Re-activate only if we believe we are not active. Used on the repair
    /// paths, where the session may have been torn down under us and the
    /// engine will refuse to start until it is back.
    func ensureActive() {
        guard !isActive else { return }
        activate()
    }

    /// The session being inactive is not a state this app may rest in, and
    /// until now nothing was watching for it.
    ///
    /// Measured on the phone: the moment the page takes WebKit's
    /// own microphone instead of the bridge, this session is interrupted —
    /// `audio interrupted (call, Siri, or another app)` — and **no
    /// interruption-ended notification ever arrives**. Every existing route
    /// back is on a capture path (`ensureActive` from `MicBridge`), and
    /// those are exactly the paths that are dormant when the page is on
    /// WebKit's microphone, so the session simply stayed inactive for the
    /// rest of the run.
    ///
    /// That matters for where the sound comes out. While this session is
    /// active, `.playAndRecord` + `.videoChat` pins the output to the
    /// loudspeaker so firmly that the route cannot be moved to the receiver
    /// even on purpose (see `probeForceReceiver`). While it is inactive, the
    /// WKWebView's own session — in another process, with its own category
    /// and no `.defaultToSpeaker` — is what the system is routing for, and
    /// that is the configuration iOS puts on the earpiece.
    ///
    /// Backed off, because an activation that fails because something else
    /// holds the input will fail the same way a second later, and the one
    /// thing this app has learned the hard way is not to answer a fault with
    /// a loop.
    private static let recoveryBackoff: [TimeInterval] = [1, 2, 5, 10, 20]
    private var recoveryAttempts = 0
    private var nextRecoveryAttempt = Date.distantPast

    func recoverIfInactive(reason: String) {
        guard !isActive, Date() >= nextRecoveryAttempt else { return }
        let delay = Self.recoveryBackoff[min(recoveryAttempts, Self.recoveryBackoff.count - 1)]
        recoveryAttempts += 1
        nextRecoveryAttempt = Date().addingTimeInterval(delay)
        Diagnostics.log("audio session is not active (\(reason)) — attempt \(recoveryAttempts) to get it back")
        activate()
    }

    func deactivate() {
        onMain {
            guard self.isActive else { return }
            self.isActive = false
            self.beginSelfInflictedChange()
            do {
                try AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
                Diagnostics.log("audio session deactivated")
            } catch {
                Diagnostics.log("audio session failed to deactivate: \(error.localizedDescription)")
            }
        }
    }

    /// `.mixWithOthers` is the one that matters, and it is the root fix.
    ///
    /// This app has two audio sessions, not one: ours, and the WKWebView's,
    /// which lives in a different process and owns the page's playback and
    /// its `AudioContext`. Without `.mixWithOthers` both are exclusive, and
    /// on a device they take the input from each other in a loop that never
    /// ends — measured on an iPhone 13:
    ///
    ///     our engine starts → the page's AudioContext is interrupted
    ///       → we resume it → WebKit re-activates its session
    ///       → our input becomes in[none] and our engine stops
    ///       → liveness notices → our engine starts → …
    ///
    /// Every three seconds, indefinitely, with both directions of audio dead
    /// for most of each cycle. `AVAudioSessionErrorCodeCannotInterruptOthers`
    /// — the error that ended capture in the original report — is the same
    /// fact seen from the other side: we asked to interrupt a session that
    /// would not yield.
    ///
    /// With this option set, that fight does not happen. Same build, same
    /// phone, same minute: **zero** interruptions, one capture start instead
    /// of eight, the context `running` throughout, and — for the first time
    /// in this app's life — ninety seconds of capture with the screen off at
    /// a steady 47,947 frames per second. It was reasoned against before it
    /// was tried, on the grounds that it might cost background priority or
    /// the voice-processing path. It costs neither: the log still reads
    /// `voice processing on`, and the screen-off run above is the background
    /// priority working.
    ///
    /// `.allowBluetoothA2DP` (intended as a car-too-quiet
    /// fix). This was believed to move the output route to the A2DP media
    /// profile instead of HFP. **It does not do that, and never has.**
    /// Logged route samples show zero A2DP routes, ever. A `.playAndRecord`
    /// session with voice processing on is carried as a call, and on
    /// CarPlay that means the car's telephony channel regardless of this
    /// option; on a Bluetooth headset it means HFP, for the same reason —
    /// Apple gives HFP priority over A2DP whenever both are offered and a
    /// recording session is active. The option is left set because it is
    /// harmless, not because it fixes the car being quiet; see that report's
    /// §3, fix 2, for the (unverified) approach that might actually move the
    /// route. The claim that input still comes from the phone's own mic
    /// either way is also contradicted by the logs: in the one measured
    /// CarPlay session, input moved to the car's microphone too.
    private static let options: AVAudioSession.CategoryOptions = [
        .allowBluetooth, .allowBluetoothA2DP, .defaultToSpeaker, .mixWithOthers,
    ]

    /// Output ports that already put sound somewhere a person can hear it
    /// without holding the phone to an ear. `.defaultToSpeaker` above is
    /// only a hint, and `.videoChat`'s voice-processing IO path has been
    /// observed to leave the route on the built-in receiver regardless —
    /// silent unless the phone is held like a handset. `routeToSpeakerIfNoHeadset`
    /// is the explicit fix; this set is what it must never override, because
    /// doing so while AirPods are connected would break the one case that
    /// already works correctly.
    private static let externalOutputTypes: Set<AVAudioSession.Port> = [
        .headphones, .bluetoothA2DP, .bluetoothHFP, .bluetoothLE, .airPlay, .carAudio, .usbAudio
    ]

    /// Forces the route to the loudspeaker, but only when nothing external
    /// is already carrying the output. Safe to call repeatedly — on
    /// activation and again on every route change — since it is a no-op
    /// whenever a headset, car, or AirPlay device is the current output.
    private func routeToSpeakerIfNoHeadset() {
        let session = AVAudioSession.sharedInstance()
        let outputs = session.currentRoute.outputs
        guard !outputs.contains(where: { Self.externalOutputTypes.contains($0.portType) }) else { return }
        beginSelfInflictedChange()
        do {
            try session.overrideOutputAudioPort(.speaker)
            // The route AFTER the call, not before: an override that returns
            // without throwing has still only *asked*, and on a device with
            // two audio sessions in two processes the answer is not always
            // yes. Printing the outcome is the difference between evidence
            // and a claim.
            Diagnostics.log("routed to speaker — no external output present — now \(routeDescription())")
        } catch {
            Diagnostics.log("speaker override failed: \(error.localizedDescription)")
        }
    }

    /// The receiver is never a resting state for this app.
    ///
    /// `.defaultToSpeaker` decides where a *fresh* route goes, and
    /// `routeToSpeakerIfNoHeadset` at activation decides where this one
    /// started. Neither of them is a promise about five minutes from now:
    /// an override lasts only as long as the route it was applied to, a
    /// route can be reconfigured by an interruption, by the other audio
    /// session this process shares the device with, or by a category change
    /// in the WKWebView's process that we get no useful notification about.
    /// So the app checks the one thing that actually matters — is the sound
    /// coming out of the little speaker you have to hold to your ear — and
    /// undoes it wherever it finds it. Called from every route change and
    /// from the session's own heartbeat.
    ///
    /// A no-op in the overwhelmingly common case, which is why it can
    /// afford to be asked so often: no receiver, no work, no log line, and
    /// no `beginSelfInflictedChange` to widen the quiet window.
    func enforceSpeakerRoute(reason: String) {
        guard isActive, !speakerEnforcementSuspended, isOnReceiver else { return }
        // Rate-limited because a *failing* override would otherwise print
        // once a second forever. The failure is worth knowing about; a
        // thousand copies of it are not.
        if Date().timeIntervalSince(lastReceiverRescue) > 5 {
            lastReceiverRescue = Date()
            Diagnostics.log("stranded on the receiver after \(reason) — putting the sound back on the speaker")
        }
        routeToSpeakerIfNoHeadset()
    }

    /// Set only by the route probe, which forces the receiver on purpose to
    /// find out what it measures like. Nothing in the shipping paths sets
    /// it, and it is here rather than in the probe because the rule it
    /// suspends lives here.
    var speakerEnforcementSuspended = false
    private var lastReceiverRescue = Date.distantPast

    /// Puts the session on the built-in receiver on purpose, by dropping
    /// `.defaultToSpeaker` for as long as the probe needs it.
    ///
    /// Only `RouteProbe` calls this, and it exists because of a measurement
    /// that came back meaningless without it: with `.defaultToSpeaker` in
    /// the options, `overrideOutputAudioPort(.none)` is not "no override",
    /// it is still the loudspeaker — so an A/B between override-off and
    /// override-speaker compares the speaker with itself (-42.5 dBFS vs
    /// -43.8 dBFS). Forcing the earpiece is the only way to find
    /// out what the earpiece measures like, and therefore whether the
    /// microphone can tell the two apart at all.
    func probeForceReceiver() {
        speakerEnforcementSuspended = true
        var options = Self.options
        options.remove(.defaultToSpeaker)
        applyProbeOptions(options, label: "forcing receiver")
    }

    func probeRestoreSpeakerDefault() {
        speakerEnforcementSuspended = false
        applyProbeOptions(Self.options, label: "restoring")
        routeToSpeakerIfNoHeadset()
    }

    private func applyProbeOptions(_ options: AVAudioSession.CategoryOptions, label: String) {
        let session = AVAudioSession.sharedInstance()
        do {
            beginSelfInflictedChange()
            try session.setCategory(.playAndRecord, mode: .videoChat, options: options)
            try session.overrideOutputAudioPort(.none)
            Diagnostics.log("[probe] \(label): \(snapshot())")
        } catch {
            Diagnostics.log("[probe] \(label) failed: \(error.localizedDescription)")
        }
    }

    /// The shipping configuration, so the mode matrix can name it as one row
    /// among the candidates rather than hard-coding a copy that drifts.
    static var shippingOptions: AVAudioSession.CategoryOptions { options }

    /// Wear an arbitrary `(mode, options, override)` for as long as the mode
    /// matrix needs it. Probe-only, and it takes the whole configuration
    /// rather than a delta because the thing being compared IS the whole
    /// configuration — a matrix row that inherited half its settings from the
    /// row before it would be measuring the wrong app.
    ///
    /// `speakerEnforcementSuspended` goes up for the duration: the receiver
    /// is a state this app refuses to rest in, and one of the candidate rows
    /// exists precisely to find out whether it lands there.
    @discardableResult
    func probeApply(mode: AVAudioSession.Mode,
                    options: AVAudioSession.CategoryOptions,
                    override: AVAudioSession.PortOverride,
                    label: String) -> Bool {
        speakerEnforcementSuspended = true
        let session = AVAudioSession.sharedInstance()
        do {
            beginSelfInflictedChange()
            try session.setCategory(.playAndRecord, mode: mode, options: options)
            try session.setActive(true, options: [])
            isActive = true
            try session.overrideOutputAudioPort(override)
            Diagnostics.log("[matrix] applied \(label): \(snapshot())")
            return true
        } catch {
            // A mode that `.playAndRecord` will not accept is a real answer
            // about that candidate, not a failure of the experiment. It is
            // logged as a row outcome and the matrix carries on.
            Diagnostics.log("[matrix] \(label) REFUSED by the system: \(error.localizedDescription)")
            return false
        }
    }

    /// Restores the shipping configuration after the matrix has run, so the
    /// process is not left wearing an experiment.
    func probeRestoreShipping() {
        speakerEnforcementSuspended = false
        activate()
    }

    /// Call immediately before anything of ours that reconfigures audio —
    /// activating the session, starting or stopping the engine. Route
    /// changes arriving in the window that follows are ours.
    func beginSelfInflictedChange() {
        quietUntil = Date().addingTimeInterval(selfInflictedWindow)
    }

    /// Asked for up front rather than at the moment the conversation starts,
    /// so the system prompt lands while the phone is in the user's hand and not
    /// halfway through a connect.
    func requestMicrophonePermission() {
        AVAudioSession.sharedInstance().requestRecordPermission { granted in
            Diagnostics.log("microphone permission: \(granted ? "granted" : "denied")")
        }
    }

    func routeDescription() -> String {
        let route = AVAudioSession.sharedInstance().currentRoute
        let inputs = route.inputs.map { "\($0.portName) (\($0.portType.rawValue))" }.joined(separator: ", ")
        let outputs = route.outputs.map { "\($0.portName) (\($0.portType.rawValue))" }.joined(separator: ", ")
        return "in[\(inputs.isEmpty ? "none" : inputs)] out[\(outputs.isEmpty ? "none" : outputs)]"
    }

    /// True when the output is the little receiver at the top of the phone —
    /// the one you have to hold to your ear. The single fact this whole
    /// route argument is about, asked as a question rather than inferred
    /// from a route string somewhere else.
    var isOnReceiver: Bool {
        AVAudioSession.sharedInstance().currentRoute.outputs.contains { $0.portType == .builtInReceiver }
    }

    // MARK: - instrumentation

    /// Everything `AVAudioSession` will say about itself, on one line.
    ///
    /// `category`, `mode` and `categoryOptions` are OUR session's settings
    /// and nobody else's; `currentRoute` and `isOtherAudioPlaying` are
    /// system facts that include the WKWebView's separate session in the
    /// other process. Reading all five together is the only way to tell
    /// "our configuration moved" from "someone else's did".
    func snapshot() -> String {
        let session = AVAudioSession.sharedInstance()
        let category = session.category.rawValue.replacingOccurrences(of: "AVAudioSessionCategory", with: "")
        let mode = session.mode.rawValue.replacingOccurrences(of: "AVAudioSessionMode", with: "")
        return "cat=\(category) mode=\(mode) opts=[\(Self.describe(session.categoryOptions))] "
            + "\(routeDescription()) vol=\(String(format: "%.2f", session.outputVolume)) "
            + "otherAudio=\(session.isOtherAudioPlaying) weThinkActive=\(isActive)"
    }

    /// One named observation. Stages come from the app's own lifecycle and
    /// from the page (`stage` script messages), so the log reads as a
    /// sequence and the line where the route moved is the line to look at.
    func logSnapshot(_ stage: String) {
        Diagnostics.log("[route] \(stage): \(snapshot())")
    }

    private static func describe(_ options: AVAudioSession.CategoryOptions) -> String {
        var names: [String] = []
        if options.contains(.mixWithOthers) { names.append("mixWithOthers") }
        if options.contains(.duckOthers) { names.append("duckOthers") }
        if options.contains(.allowBluetooth) { names.append("allowBluetooth") }
        if options.contains(.defaultToSpeaker) { names.append("defaultToSpeaker") }
        if options.contains(.interruptSpokenAudioAndMixWithOthers) { names.append("interruptSpokenAudio") }
        if options.contains(.allowBluetoothA2DP) { names.append("allowBluetoothA2DP") }
        if options.contains(.allowAirPlay) { names.append("allowAirPlay") }
        if options.contains(.overrideMutedMicrophoneInterruption) { names.append("overrideMutedMicInterruption") }
        return names.joined(separator: ",")
    }

    /// A 1 Hz watch that logs whenever the snapshot above changes.
    ///
    /// Not for the shipping app — a route can move without a notification
    /// reaching us (another process's session change is not always our
    /// news), and the only way to catch that is to look. Started by the
    /// route probe, which is the only caller.
    func startRouteWatch() {
        guard routeWatch == nil else { return }
        lastSnapshot = snapshot()
        Diagnostics.log("[route] watch starts: \(lastSnapshot)")
        routeWatch = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            guard let self = self else { return }
            let now = self.snapshot()
            guard now != self.lastSnapshot else { return }
            self.lastSnapshot = now
            Diagnostics.log("[route] moved with no notification of ours: \(now)")
        }
    }


    // MARK: - notifications

    /// Audio session notifications arrive on whatever thread the system
    /// feels like. Everything downstream of them touches the web view and
    /// the engine, so they all land on main first.
    private func onMain(_ work: @escaping () -> Void) {
        if Thread.isMainThread { work() } else { DispatchQueue.main.async(execute: work) }
    }

    @objc private func handleInterruption(_ note: Notification) {
        guard let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
              let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
        onMain {
            switch type {
            case .began:
                // The system has deactivated us. Saying so keeps
                // `ensureActive` honest on the way back.
                self.isActive = false
                Diagnostics.log("audio interrupted (call, Siri, or another app)")
            case .ended:
                var shouldResume = true
                if let optionsRaw = note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt {
                    shouldResume = AVAudioSession.InterruptionOptions(rawValue: optionsRaw).contains(.shouldResume)
                }
                Diagnostics.log("audio interruption ended (shouldResume=\(shouldResume))")
                // Resume regardless of the hint. `shouldResume` is advice aimed
                // at media players; a conversation that has gone deaf is worse
                // than one that politely waits to be told it may speak.
                self.activate()
                self.onInterruptionEnded?()
            @unknown default:
                break
            }
        }
    }

    @objc private func handleRouteChange(_ note: Notification) {
        let raw = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt ?? 0
        let reason = AVAudioSession.RouteChangeReason(rawValue: raw) ?? .unknown
        onMain { self.routeChanged(reason) }
    }

    private func routeChanged(_ reason: AVAudioSession.RouteChangeReason) {
        let route = routeDescription()
        let moved = route != lastRoute
        lastRoute = route

        // BEFORE the verdict, and regardless of it. The two questions this
        // method used to answer with one branch are separate: "should the
        // capture graph be rebuilt" is about whether the change was news,
        // and suppressing our own echoes there is right. "Is the output
        // somewhere a person can hear it" is not a question about who
        // caused the change, and answering it only for changes that pass
        // the news test is how the app could end up on the receiver and
        // stay there — a self-inflicted change is exactly as inaudible as
        // any other one.
        enforceSpeakerRoute(reason: "route change (\(describe(reason)))")

        let verdict: String
        if Date() < quietUntil {
            // Ours. This is the line that used to be a rebuild, and the
            // rebuild was the storm.
            verdict = "ours — not rebuilding"
        } else if deviceChange(reason) || moved {
            verdict = "rebuilding"
            scheduleRebuild(reason)
        } else {
            verdict = "same route — not rebuilding"
        }
        Diagnostics.log("route change (\(describe(reason))) — now \(route) — \(verdict)")
        // The route string alone cannot say WHY it moved. Category and mode
        // belong to our session; if they read the same across a change that
        // put us on the receiver, the change came from somewhere else.
        logSnapshot("after route change (\(describe(reason))) — \(verdict)")
    }

    /// A device appearing or disappearing is news even when the route
    /// description happens to read the same.
    private func deviceChange(_ reason: AVAudioSession.RouteChangeReason) -> Bool {
        reason == .oldDeviceUnavailable || reason == .newDeviceAvailable
    }

    private func scheduleRebuild(_ reason: AVAudioSession.RouteChangeReason) {
        pendingReasons.append(describe(reason))
        let window = pendingWindow.add(isDeviceChange: deviceChange(reason),
                                        short: coalesceWindow,
                                        long: deviceCoalesceWindow)
        pendingRebuild?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self = self else { return }
            let reasons = self.pendingReasons
            self.pendingReasons = []
            self.pendingWindow.reset()
            self.pendingRebuild = nil
            let summary = reasons.count > 1
                ? "\(reasons.count) route changes (\(Set(reasons).sorted().joined(separator: ", ")))"
                : reasons.first ?? "route change"
            self.onRouteChange?(summary)
        }
        pendingRebuild = work
        DispatchQueue.main.asyncAfter(deadline: .now() + window, execute: work)
    }

    @objc private func handleMediaServicesReset(_ note: Notification) {
        // Rare, and total: every audio object in the process is dead. The
        // only correct response is to build the whole thing again.
        onMain {
            Diagnostics.log("media services were reset — rebuilding audio")
            self.isActive = false
            self.activate()
            self.onInterruptionEnded?()
        }
    }

    private func describe(_ reason: AVAudioSession.RouteChangeReason) -> String {
        switch reason {
        case .unknown: return "unknown"
        case .newDeviceAvailable: return "device plugged in"
        case .oldDeviceUnavailable: return "device unplugged"
        case .categoryChange: return "category change"
        case .override: return "override"
        case .wakeFromSleep: return "wake from sleep"
        case .noSuitableRouteForCategory: return "no suitable route"
        case .routeConfigurationChange: return "route reconfigured"
        @unknown default: return "unhandled"
        }
    }
}
