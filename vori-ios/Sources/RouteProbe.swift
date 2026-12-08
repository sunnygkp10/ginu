import AVFoundation
import MediaPlayer
import UIKit
import WebKit

/// The instrument that answers "which layer moves the output route to the
/// earpiece", on the device, without a person in the loop.
///
/// ## Why this exists at all
///
/// The bug it was written for — vori's voice coming out of the receiver
/// instead of the loudspeaker — was first "fixed" by reasoning about which
/// call ought to have reasserted the speaker, and the reasoning was wrong.
/// It could not have been checked either, because the only witness available
/// was a person holding the phone. This is the replacement: a session that
/// walks through the same stages a real remote connection walks through, in
/// the same shell, with the same bridge, and prints what `AVAudioSession`
/// says at each one.
///
/// It is reached only by launching with `--route-probe` (add
/// `--probe-acoustic` for the loudspeaker/earpiece measurement below), which
/// is how `devicectl` starts it from the Mac. Tapping the icon runs the real
/// app exactly as before.
///
/// **Everything it finds goes to the device log and nowhere else** — read it
/// with `devicectl … --console` or `idevicesyslog`. It renders a black
/// screen on purpose. The first version of this file put the session dump in
/// a text view, which meant an audio-session diagnostic appearing on the
/// phone of someone who was trying to use the app; a probe must not be a
/// thing that happens to you.
///
/// ## The stages, and why these
///
/// The candidate causes each have a different signature, and the sequence is
/// arranged so that at most one stage can be the one that moves the route:
///
/// 1. `plain_media` — an ordinary `<audio>` element playing a generated tone.
///    WebKit's own audio session, no capture anywhere. If the route is on the
///    speaker here, plain playback is not the problem.
/// 2. `gum` — `getUserMedia`, which the bridge turns into native
///    `AVAudioEngine` capture with voice processing (AUVoiceIO) engaged. The
///    suspect the previous attempt bet on.
/// 3. `pc` — a loopback `RTCPeerConnection` pair inside the page. Real SDP,
///    real ICE, real remote track, no network needed.
/// 4. `remote_track` — that remote track attached to an `<audio>` element
///    with the same silent gain graph beside it that `rtc.ts` builds on iOS.
///    This is the moment the real app starts making noise.
///
/// ## The acoustic measurement
///
/// `AVAudioSession.currentRoute` is what the system will *tell* us. With two
/// audio sessions in two processes it is not automatically the same thing as
/// where the sound physically comes out, and believing it is how the last fix
/// got shipped unverified. So `--probe-acoustic` plays the tone twice, once
/// with the override off and once with it on, and reads the level the phone's
/// own microphone hears each time (voice processing off, or the echo
/// canceller would remove exactly the signal being measured). The loudspeaker
/// fires into the same body the microphones are in; the receiver is a small
/// driver aimed at an ear. The difference is tens of dB, and it is a fact
/// about hardware rather than about what a session says.
final class RouteProbe {

    static var isEnabled: Bool {
        ProcessInfo.processInfo.arguments.contains("--route-probe")
    }

    static var isAcoustic: Bool {
        ProcessInfo.processInfo.arguments.contains("--probe-acoustic")
    }

    /// Runs the probe with the native microphone bridge switched OFF, so
    /// `getUserMedia` reaches WebKit's own capture — the state the real app
    /// is in whenever the bridge has fallen back (`useDeviceMic(true)`,
    /// `micfallback`) or the native-microphone preference is off. WebKit
    /// captures in its own process with its own `AVAudioSession`, and what
    /// that session asks for is not something this app gets a vote on.
    static var usesWebKitMic: Bool {
        ProcessInfo.processInfo.arguments.contains("--probe-webkit-mic")
    }

    /// The control condition for the session recovery — see the probe tick.
    static var recoveryDisabled: Bool {
        ProcessInfo.processInfo.arguments.contains("--probe-no-recovery")
    }

    /// The mode matrix — see `RouteProbeViewController.runModeMatrix`. Walks
    /// every candidate `(mode, options, override)` back to back in one run
    /// and measures four things per row.
    static var isModeMatrix: Bool {
        ProcessInfo.processInfo.arguments.contains("--probe-modes")
    }
}

/// One candidate audio-session configuration, and everything the matrix
/// needs to score it.
struct AudioCandidate {
    let key: String
    let mode: AVAudioSession.Mode
    let options: AVAudioSession.CategoryOptions
    let override: AVAudioSession.PortOverride
    /// Why this row is in the table. Printed with the result so the log reads
    /// as an argument rather than a dump.
    let rationale: String
}

final class RouteProbeViewController: UIViewController {

    private let origin: URL
    private var webView: WKWebView!
    private let mic = MicBridge()

    /// Where the probe page claims to come from. A real https origin, so the
    /// page is a secure context and `RTCPeerConnection` and the media APIs
    /// are all available — `loadSimulatedRequest` gives us that without the
    /// server needing to serve anything.
    private var probeURL: URL { origin.appendingPathComponent("__vori_route_probe") }

    init(origin: URL) {
        self.origin = origin
        super.init(nibName: nil, bundle: nil)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) is not used — this app has no storyboards")
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        overrideUserInterfaceStyle = .dark
        view.backgroundColor = .black
        buildWebView()
        // Offscreen, and only for its slider — see `pushSystemVolumeToMax`.
        let volume = MPVolumeView(frame: CGRect(x: -2000, y: -2000, width: 200, height: 20))
        view.addSubview(volume)
        volumeView = volume
        // The matrix drives voice processing itself, row by row; the acoustic
        // A/B needs it off throughout or the canceller removes the very
        // signal being measured.
        mic.preferVoiceProcessing = !(RouteProbe.isAcoustic || RouteProbe.isModeMatrix)
        AudioSessionController.shared.onRouteChange = { reason in
            Diagnostics.log("[route] probe saw a coalesced route change: \(reason)")
        }

        AudioSessionController.shared.logSnapshot("app launched, before anything")
        AudioSessionController.shared.activate()
        AudioSessionController.shared.requestMicrophonePermission()
        AudioSessionController.shared.startRouteWatch()
        UIApplication.shared.isIdleTimerDisabled = true
        // The probe's stand-in for the session screen's heartbeat, so the
        // two things the real app now checks every second are checked here
        // too and can be watched working.
        Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { _ in
            // Both of these reassert the SHIPPING configuration, which during
            // the matrix would overwrite the row being measured a second
            // after it was applied. The matrix is the one run where the app's
            // own corrective reflexes have to be held down.
            guard !RouteProbe.isModeMatrix else { return }
            AudioSessionController.shared.enforceSpeakerRoute(reason: "probe tick")
            // `--probe-no-recovery` is the control: the same run with the
            // new session recovery switched off, so anything that happens
            // to the page's microphone can be attributed to the change or
            // cleared of it instead of argued about.
            guard !RouteProbe.recoveryDisabled else { return }
            AudioSessionController.shared.recoverIfInactive(reason: "probe tick")
        }

        Diagnostics.log("route probe starting (acoustic: \(RouteProbe.isAcoustic), modes: \(RouteProbe.isModeMatrix)) against \(probeURL.absoluteString)")
        let html = RouteProbe.isModeMatrix ? Self.matrixPage : Self.page
        webView.loadSimulatedRequest(URLRequest(url: probeURL), responseHTML: html)
    }

    private func buildWebView() {
        let controller = WKUserContentController()
        // The same bridge the real session installs, so `getUserMedia` goes
        // through the native microphone exactly as it does in production. A
        // probe on a different code path would be measuring a different app.
        // `--probe-webkit-mic` installs it disabled, which is a pass-through
        // to WebKit's own capture — the other configuration the real app
        // runs in, and the one this probe exists to compare against.
        let bridged = !RouteProbe.usesWebKitMic
        controller.addUserScript(WKUserScript(source: NativeMicScript.source(enabled: bridged),
                                              injectionTime: .atDocumentStart,
                                              forMainFrameOnly: true))
        controller.add(WeakScriptMessageHandler(target: self), name: "voriNative")

        let configuration = WKWebViewConfiguration()
        configuration.userContentController = controller
        configuration.allowsInlineMediaPlayback = true
        configuration.mediaTypesRequiringUserActionForPlayback = []
        configuration.defaultWebpagePreferences.allowsContentJavaScript = true

        webView = WKWebView(frame: .zero, configuration: configuration)
        webView.uiDelegate = self
        webView.isInspectable = true
        webView.translatesAutoresizingMaskIntoConstraints = false
        webView.isHidden = true
        view.addSubview(webView)
        NSLayoutConstraint.activate([
            webView.topAnchor.constraint(equalTo: view.topAnchor),
            webView.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            webView.heightAnchor.constraint(equalToConstant: 1),
        ])
    }

    // MARK: - the acoustic A/B

    /// Sampling windows. The settle is generous because a route change takes
    /// a moment to take physical effect and a measurement that starts inside
    /// the change measures the change.
    private static let settle: TimeInterval = 1.5
    private static let window: TimeInterval = 4

    private var acousticStarted = false

    /// Forces the output one way, waits, and reads what the microphone
    /// heard. Done twice — override off, then override on — so the two
    /// numbers can be compared against each other rather than against an
    /// absolute nobody has calibrated.
    private func runAcousticAB() {
        guard RouteProbe.isAcoustic, !acousticStarted else { return }
        acousticStarted = true
        // Three legs, and the first one is the calibration the first version
        // of this experiment was missing. Without a reading taken while the
        // output is definitely the earpiece there is nothing to compare the
        // other two against, and two readings of the same loudspeaker look
        // exactly like a measurement that proved something.
        AudioSessionController.shared.probeForceReceiver()
        measure(label: "FORCED RECEIVER (no defaultToSpeaker)", override: .none) {
            AudioSessionController.shared.probeRestoreSpeakerDefault()
            self.measure(label: "override OFF (defaultToSpeaker in force)", override: .none) {
                self.measure(label: "override SPEAKER", override: .speaker) {
                    Diagnostics.log("[acoustic] done — leg 1 is the earpiece; legs 2 and 3 should be much louder")
                }
            }
        }
    }

    /// Does asking for the speaker, at the moment the sound is already
    /// playing, actually move it — and does it stay moved?
    ///
    /// This is the question the previous fix assumed the answer to. Two
    /// audio sessions in two processes means "the call returned without
    /// throwing" and "the output moved" are different claims, and a route
    /// that comes back for a second and then goes again is a third thing
    /// still. So: read, ask, read immediately, and read again four times
    /// over the next fifteen seconds.
    private var reassertDone = false

    private func runReassert() {
        guard !reassertDone else { return }
        reassertDone = true
        AudioSessionController.shared.logSnapshot("reassert: before")
        let receiverBefore = AudioSessionController.shared.isOnReceiver
        do {
            try AVAudioSession.sharedInstance().overrideOutputAudioPort(.speaker)
            Diagnostics.log("[reassert] override(.speaker) returned — was on receiver: \(receiverBefore)")
        } catch {
            Diagnostics.log("[reassert] override(.speaker) FAILED: \(error.localizedDescription)")
        }
        AudioSessionController.shared.logSnapshot("reassert: immediately after")
        for delay in [1.0, 3.0, 8.0, 15.0] {
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) {
                AudioSessionController.shared.logSnapshot("reassert: +\(Int(delay))s")
            }
        }
    }

    // MARK: - the mode matrix

    /// The candidates, and the calibration that has to come first.
    ///
    /// The first two rows are not candidates at all — they are the answer to
    /// "can this instrument tell two known-different states apart", which the
    /// previous round of this experiment never established and therefore
    /// could not quote a number from. `.default` without `.defaultToSpeaker`
    /// and with the override off is the configuration that should land on the
    /// receiver; the same thing with the override on is the loudspeaker. If
    /// those two rows come back within a few dB of each other, **every
    /// loudness number below is worthless** — that is the point of running
    /// them, and the result is reported either way rather than assumed.
    ///
    /// `.videoChat` is present because it is what ships. `.voiceChat` is the
    /// other call mode. `.default` and `.spokenAudio` are the two candidates
    /// for leaving the call volume scale behind, which is the thing the
    /// system log says we are stuck on at maximum.
    private static var candidates: [AudioCandidate] {
        let ship = AudioSessionController.shippingOptions
        var noSpeaker = ship
        noSpeaker.remove(.defaultToSpeaker)
        return [
            AudioCandidate(key: "CALIB-receiver", mode: .default, options: noSpeaker,
                           override: .none,
                           rationale: "calibration: the earpiece, if it is reachable at all"),
            AudioCandidate(key: "CALIB-speaker", mode: .default, options: noSpeaker,
                           override: .speaker,
                           rationale: "calibration: the same session forced to the loudspeaker"),
            AudioCandidate(key: "videoChat(SHIPPING)", mode: .videoChat, options: ship,
                           override: .none,
                           rationale: "what ships today — the configuration iOS bills as PhoneCall"),
            AudioCandidate(key: "voiceChat", mode: .voiceChat, options: ship,
                           override: .none,
                           rationale: "the other call mode; previously rejected as quieter, never measured"),
            AudioCandidate(key: "default+defaultToSpeaker", mode: .default, options: ship,
                           override: .none,
                           rationale: "the proposal: off the call scale, still on the loudspeaker"),
            AudioCandidate(key: "spokenAudio+defaultToSpeaker", mode: .spokenAudio, options: ship,
                           override: .none,
                           rationale: "media scale with a speech-shaped processing hint"),
        ]
    }

    /// Windows, all deliberately generous.
    ///
    /// `aecConverge` is the one that is not arbitrary: AUVoiceIO's canceller
    /// adapts to the room, and a measurement taken before it has converged
    /// scores the algorithm's first second rather than its steady state.
    private static let rowSettle: TimeInterval = 2.0
    private static let engineSettle: TimeInterval = 1.5
    private static let toneSettle: TimeInterval = 1.5
    private static let aecConverge: TimeInterval = 5.0
    private static let floorWindow: TimeInterval = 3.0
    private static let toneWindow: TimeInterval = 4.0

    /// One row's four readings, in dBFS at the tap.
    private struct Row {
        let candidate: AudioCandidate
        var applied = false
        var route = "?"
        var volumeAtRow: Float = -1
        /// Noise floor and tone level, voice processing OFF then ON.
        var floorVPOff: Double = .nan
        var toneVPOff: Double = .nan
        var toneVPOn: Double = .nan
        var floorVPOn: Double = .nan
        /// The configuration **in force** at each of the two tone readings,
        /// which is not the same thing as the configuration that was asked
        /// for. Phase 2 established that starting the capture engine with
        /// voice processing on rewrites the mode, so a row labelled
        /// `.default` is only a `.default` measurement on its VP-off leg, and
        /// the table has to say so rather than let the label imply it.
        var effectiveVPOff = "?"
        var effectiveVPOn = "?"

        /// Loudness, expressed as how far the phone's own output rises above
        /// its own noise floor at its own microphone. A ratio rather than an
        /// absolute, because input gain is demonstrably NOT the same across
        /// session modes — measured, the same silent room read
        /// −82 dBFS under `.videoChat` and −24 dBFS under `.default` — and an
        /// absolute dBFS would fold that difference into the answer and call
        /// it loudness.
        var outputSNR: Double { toneVPOff - floorVPOff }
        /// Echo suppression: how much that same ratio collapses when the
        /// canceller is switched on. A ratio of ratios, for the same reason —
        /// it is the canceller's work with every gain stage either side of it
        /// divided out.
        var echoSuppression: Double { outputSNR - (toneVPOn - floorVPOn) }
    }

    private var rows: [Row] = []
    private var matrixStarted = false
    private var volumeView: MPVolumeView?
    /// Set by the self-test in phase 3. Until it is true, no acoustic number
    /// from this run may be quoted, and the matrix says so rather than
    /// printing one anyway.
    private var toneGateProven = false

    /// A flat list of timed steps, run in order. The matrix is sixty-odd
    /// waits deep and writing it as nested closures produced something nobody
    /// could check against the table it is supposed to fill in. A step may
    /// append more steps; `drain` picks them up.
    private var steps: [(delay: TimeInterval, work: () -> Void)] = []

    private func drain() {
        guard !steps.isEmpty else { return }
        let step = steps.removeFirst()
        DispatchQueue.main.asyncAfter(deadline: .now() + step.delay) { [weak self] in
            step.work()
            self?.drain()
        }
    }

    /// Everything the matrix concludes, kept in the process as well as logged.
    ///
    /// `idevicesyslog` drops lines. It is not a theoretical worry: run 1 of
    /// this matrix lost every `stage` line the page posted while keeping the
    /// `[matrix]` ones, because `libEmbeddedSystemAUs` was filling the relay
    /// with forty errors a second. A result that only exists on a lossy cable
    /// is a result that can go missing, so it is written to a file in the app
    /// container too and pulled off with `devicectl device copy from`.
    private var transcript: [String] = []

    private func record(_ line: String) {
        transcript.append(line)
        Diagnostics.log(line)
    }

    private func writeTranscript() {
        guard let dir = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first else { return }
        let url = dir.appendingPathComponent("matrix.txt")
        do {
            try transcript.joined(separator: "\n").write(to: url, atomically: true, encoding: .utf8)
            Diagnostics.log("[matrix] transcript written to \(url.path)")
        } catch {
            Diagnostics.log("[matrix] could not write transcript: \(error.localizedDescription)")
        }
    }

    func runModeMatrix() {
        guard RouteProbe.isModeMatrix, !matrixStarted else { return }
        matrixStarted = true
        record("[matrix] ==== starting ====")
        mic.probeInstallTone(sampleRate: 48000)
        enqueueVolumeScalePhase()
        enqueueModeOverridePhase()
        steps.append((0.5, { [weak self] in self?.enqueueAcousticPhase() }))
        drain()
    }

    // MARK: phase 1 — which volume scale is each mode on

    /// The question the system log asked and could not answer on its own.
    ///
    /// `audiomxd` says vori's session sits in the **PhoneCall** volume
    /// category, and that the user was already at `oldPreferredVolume=1.0`
    /// with nowhere left to go. The programmatic version of that question
    /// needs no volume button: `AVAudioSession.outputVolume` reports the
    /// level of *whichever scale the current category is using*. So set a
    /// distinctive level under one mode, change mode, and read it back. If
    /// the number survives the change the two modes share a scale; if it
    /// jumps to something else, they do not, and the mode change is a way off
    /// a maxed-out scale onto one with headroom.
    ///
    /// Two different marks — 0.40 then 0.90 — because one would prove
    /// nothing: if both scales happened to be at the same level already, a
    /// single unchanged reading looks exactly like a shared scale.
    private func enqueueVolumeScalePhase() {
        let ship = AudioSessionController.shippingOptions

        steps.append((0.5, { [weak self] in
            self?.record("[matrix] --- phase 1: which volume scale --------------------")
            AudioSessionController.shared.probeApply(mode: .videoChat, options: ship,
                                                     override: .none, label: "videoChat")
        }))
        steps.append((1.5, { [weak self] in self?.setSystemVolume(0.40) }))
        steps.append((1.5, { [weak self] in
            self?.record(String(format: "[matrix] scale: videoChat, asked for 0.40 → outputVolume reads %.3f",
                                AVAudioSession.sharedInstance().outputVolume))
        }))
        steps.append((0.5, {
            AudioSessionController.shared.probeApply(mode: .default, options: ship,
                                                     override: .none, label: "default")
        }))
        steps.append((1.5, { [weak self] in
            self?.record(String(format: "[matrix] scale: switched to .default, CHANGED NOTHING ELSE → outputVolume reads %.3f",
                                AVAudioSession.sharedInstance().outputVolume))
        }))
        steps.append((0.5, { [weak self] in self?.setSystemVolume(0.90) }))
        steps.append((1.5, { [weak self] in
            self?.record(String(format: "[matrix] scale: default, asked for 0.90 → outputVolume reads %.3f",
                                AVAudioSession.sharedInstance().outputVolume))
        }))
        steps.append((0.5, {
            AudioSessionController.shared.probeApply(mode: .videoChat, options: ship,
                                                     override: .none, label: "videoChat")
        }))
        steps.append((1.5, { [weak self] in
            self?.record(String(format: "[matrix] scale: switched back to .videoChat → outputVolume reads %.3f "
                                + "(0.40 here means two separate scales; 0.90 means one)",
                                AVAudioSession.sharedInstance().outputVolume))
        }))
        // Left at maximum for everything that follows, so the acoustic phase
        // is measuring each mode's ceiling rather than an arbitrary setting.
        steps.append((0.5, { [weak self] in self?.setSystemVolume(1.0) }))
    }

    // MARK: phase 2 — who actually decides the mode

    /// The question that turned out to matter more than the one that was
    /// asked.
    ///
    /// Three snapshots per candidate, in the order the real app produces
    /// them: the configuration as **set**, the configuration after the
    /// capture engine starts with voice processing **off**, and the
    /// configuration after it starts with voice processing **on**. The app
    /// only ever runs in the third state.
    ///
    /// If the third snapshot does not match the first, then choosing a
    /// session mode is not something this app actually gets to do, and every
    /// candidate below is the same candidate wearing a different label.
    private func enqueueModeOverridePhase() {
        steps.append((0.5, { [weak self] in
            self?.record("[matrix] --- phase 2: does the capture engine overwrite the mode ----")
        }))
        for candidate in Self.candidates {
            steps.append((0.5, { [weak self] in
                guard let self = self else { return }
                let ok = AudioSessionController.shared.probeApply(mode: candidate.mode,
                                                                  options: candidate.options,
                                                                  override: candidate.override,
                                                                  label: candidate.key)
                self.record("[matrix] override \(candidate.key): applied=\(ok)")
            }))
            steps.append((1.0, { [weak self] in
                self?.record("[matrix] override \(candidate.key) A/as-set:     "
                             + AudioSessionController.shared.snapshot())
            }))
            steps.append((0, { [weak self] in _ = self?.mic.probeRestart(voiceProcessing: false) }))
            steps.append((1.2, { [weak self] in
                self?.record("[matrix] override \(candidate.key) B/engine-VPoff: "
                             + AudioSessionController.shared.snapshot())
            }))
            steps.append((0, { [weak self] in _ = self?.mic.probeRestart(voiceProcessing: true) }))
            steps.append((1.2, { [weak self] in
                self?.record("[matrix] override \(candidate.key) C/engine-VPon:  "
                             + AudioSessionController.shared.snapshot())
            }))
        }
    }

    // MARK: phase 3 — loudness and echo, once the instrument has proved itself

    /// The self-test first, then the rows — and the rows only if the
    /// self-test passes.
    ///
    /// Run 1 of this matrix produced an `outputSNR` within 6 dB of zero for
    /// every row, which has exactly two explanations: the tone never played,
    /// or it never stopped. Both make every number meaningless and they look
    /// identical in the results table. So the instrument now proves it can
    /// hear its own signal turn on and off, in one known configuration,
    /// before it is allowed to report anything.
    private func enqueueAcousticPhase() {
        let ship = AudioSessionController.shippingOptions
        steps.append((0.5, { [weak self] in
            guard let self = self else { return }
            self.record("[matrix] --- phase 3: self-test, then loudness and echo ----------")
            self.silencePageForever()
            AudioSessionController.shared.probeApply(mode: .videoChat, options: ship,
                                                     override: .speaker, label: "self-test")
            self.setSystemVolume(1.0)
            _ = self.mic.probeRestart(voiceProcessing: false)
            self.setTone(false)
        }))

        var floor = Double.nan
        steps.append((Self.engineSettle, { [weak self] in _ = self?.mic.takeLevelDBFS() }))
        steps.append((Self.floorWindow, { [weak self] in
            guard let self = self else { return }
            floor = self.mic.takeLevelDBFS()
            self.setTone(true)
        }))
        steps.append((Self.toneSettle, { [weak self] in _ = self?.mic.takeLevelDBFS() }))
        steps.append((Self.toneWindow, { [weak self] in
            guard let self = self else { return }
            let tone = self.mic.takeLevelDBFS()
            let separation = tone - floor
            self.toneGateProven = separation >= 6
            self.record(String(format:
                "[matrix] SELF-TEST: tone off %.1f dBFS, tone on %.1f dBFS, separation %.1f dB — %@",
                floor, tone, separation,
                self.toneGateProven
                    ? "the instrument hears its own signal; phase 3 may report numbers"
                    : "THE TONE GATE IS DEAD — no acoustic number from this run means anything"))
            self.setTone(false)
            if self.toneGateProven {
                self.rows = Self.candidates.map { Row(candidate: $0) }
                for index in self.rows.indices { self.enqueueAcousticRow(index) }
            }
            self.steps.append((1.0, { [weak self] in self?.reportMatrix() }))
        }))
    }

    private func enqueueAcousticRow(_ index: Int) {
        let candidate = rows[index].candidate

        steps.append((0.5, { [weak self] in
            guard let self = self else { return }
            self.record("[matrix] --- acoustic row \(index + 1)/\(self.rows.count): \(candidate.key) — \(candidate.rationale)")
            self.setTone(false)
            let ok = AudioSessionController.shared.probeApply(mode: candidate.mode,
                                                              options: candidate.options,
                                                              override: candidate.override,
                                                              label: candidate.key)
            self.rows[index].applied = ok
            // Each row at ITS OWN maximum, which is the comparison the whole
            // question is about: "at max on the call scale" against "at max
            // on the media scale". Run 3 got this wrong — phase 1 had left
            // the media scale at 0.90, so the two non-call rows were measured
            // 10% down and scored against two call rows at full.
            self.setSystemVolume(1.0)
        }))

        steps.append((Self.rowSettle, { [weak self] in
            guard let self = self else { return }
            self.rows[index].route = AudioSessionController.shared.routeDescription()
            self.rows[index].volumeAtRow = AVAudioSession.sharedInstance().outputVolume
            self.record("[matrix] \(candidate.key) settled: " + AudioSessionController.shared.snapshot())
        }))

        // --- voice processing OFF: the reference leg -------------------
        steps.append((0, { [weak self] in _ = self?.mic.probeRestart(voiceProcessing: false) }))
        steps.append((Self.engineSettle, { [weak self] in _ = self?.mic.takeLevelDBFS() }))
        steps.append((Self.floorWindow, { [weak self] in
            guard let self = self else { return }
            self.rows[index].floorVPOff = self.mic.takeLevelDBFS()
            self.setTone(true)
        }))
        steps.append((Self.toneSettle, { [weak self] in _ = self?.mic.takeLevelDBFS() }))
        steps.append((Self.toneWindow, { [weak self] in
            guard let self = self else { return }
            self.rows[index].toneVPOff = self.mic.takeLevelDBFS()
            self.rows[index].effectiveVPOff = AudioSessionController.shared.snapshot()
        }))

        // --- voice processing ON: the canceller at work ----------------
        // The tone stays playing across the engine rebuild on purpose: the
        // canceller needs continuous far-end signal to converge, and handing
        // it silence first would mean measuring it mid-adaptation.
        steps.append((0, { [weak self] in _ = self?.mic.probeRestart(voiceProcessing: true) }))
        steps.append((Self.aecConverge, { [weak self] in _ = self?.mic.takeLevelDBFS() }))
        steps.append((Self.toneWindow, { [weak self] in
            guard let self = self else { return }
            self.rows[index].toneVPOn = self.mic.takeLevelDBFS()
            self.rows[index].effectiveVPOn = AudioSessionController.shared.snapshot()
            self.setTone(false)
        }))
        steps.append((Self.toneSettle, { [weak self] in _ = self?.mic.takeLevelDBFS() }))
        steps.append((Self.floorWindow, { [weak self] in
            guard let self = self else { return }
            self.rows[index].floorVPOn = self.mic.takeLevelDBFS()
            self.logRow(index)
        }))
    }

    private func logRow(_ index: Int) {
        let row = rows[index]
        record(String(format:
            "[matrix] ROW %@ | applied=%@ | route=%@ | vol=%.2f | "
            + "floorVPoff=%.1f toneVPoff=%.1f toneVPon=%.1f floorVPon=%.1f | "
            + "outputSNR=%.1f dB | echoSuppression=%.1f dB",
            row.candidate.key, row.applied ? "yes" : "NO", row.route, row.volumeAtRow,
            row.floorVPOff, row.toneVPOff, row.toneVPOn, row.floorVPOn,
            row.outputSNR, row.echoSuppression))
        record("[matrix]     \(row.candidate.key) in force at the VP-off reading: \(row.effectiveVPOff)")
        record("[matrix]     \(row.candidate.key) in force at the VP-on  reading: \(row.effectiveVPOn)")
    }

    private func reportMatrix() {
        record("[matrix] ==== results ====")
        if !toneGateProven {
            record("[matrix] phase 3 did not run: the self-test failed, so there are no loudness "
                   + "or echo numbers. Phases 1 and 2 above stand on their own.")
        }
        for row in rows {
            record(String(format: "[matrix] RESULT %@ route=%@ vol=%.2f outputSNR=%.1f dB echoSuppression=%.1f dB",
                          row.candidate.key, row.route, row.volumeAtRow,
                          row.outputSNR, row.echoSuppression))
        }

        // The calibration verdict, stated by the instrument rather than left
        // for a person to eyeball — because the failure mode here is somebody
        // quoting a 2 dB difference as if it meant something.
        if let receiver = rows.first(where: { $0.candidate.key == "CALIB-receiver" }),
           let speaker = rows.first(where: { $0.candidate.key == "CALIB-speaker" }) {
            let separation = speaker.outputSNR - receiver.outputSNR
            let reachedReceiver = receiver.route.contains("Receiver")
            record(String(format:
                "[matrix] CALIBRATION: speaker %.1f dB above receiver; receiver row actually reached the receiver: %@ — %@",
                separation, reachedReceiver ? "YES" : "NO",
                (reachedReceiver && separation >= 10)
                    ? "instrument USABLE for speaker-vs-receiver"
                    : "instrument CANNOT distinguish the two drivers — do not quote a route conclusion from loudness"))
        }
        record("[matrix] ==== done — restoring the shipping configuration ====")
        setTone(false)
        writeTranscript()
        AudioSessionController.shared.probeRestoreShipping()
        _ = mic.probeRestart(voiceProcessing: true)
    }

    // MARK: the levers

    /// Asks the system for a given volume on whatever scale the current
    /// category happens to be using.
    ///
    /// There is no public API for this — `MPVolumeView`'s embedded slider is
    /// the only lever, and it may stop working in any release. So the result
    /// is never assumed: every reading is taken from `outputVolume` after the
    /// fact, and phase 1 is built to be readable even if the slider does
    /// nothing at all (both marks would simply come back unchanged, which is
    /// a visibly different pattern from two separate scales).
    private func setSystemVolume(_ value: Float) {
        guard let slider = volumeView?.subviews.compactMap({ $0 as? UISlider }).first else {
            record(String(format: "[matrix] no volume slider available — cannot ask for %.2f", value))
            return
        }
        slider.setValue(value, animated: false)
        slider.sendActions(for: .valueChanged)
    }

    /// The test signal is the engine's now, not the page's — see
    /// `MicBridge.probeInstallTone`.
    ///
    /// Phases 1 and 2 still drive the page's tone, because there the page's
    /// playback is part of the state being observed. Phase 3 does not, and
    /// `silencePageForever` says why.
    private func setTone(_ on: Bool) {
        mic.probeSetTone(on)
        guard !pageSilenced else { return }
        webView?.evaluateJavaScript("window.__probeTone && window.__probeTone(\(on));",
                                    completionHandler: nil)
    }

    private var pageSilenced = false

    /// Takes the page's sound out of the experiment for good, before any
    /// acoustic row runs.
    ///
    /// Run 3 measured a "noise floor" of −26.7 dBFS under `.default` against
    /// −83.4 dBFS under `.videoChat`. A floor is not a thing that moves by
    /// 57 dB, and the cause is in the snapshots: `otherAudio=true` on every
    /// row. The page's own tone was still sounding during the windows that
    /// were supposed to be silent — its gate is a gain ramp scheduled against
    /// `AudioContext.currentTime`, and that clock had frozen, so every
    /// `__probeTone(false)` after the freeze scheduled a ramp that will never
    /// arrive. The gate did not fail loudly; it failed by leaving the tone on.
    ///
    /// Pausing the element is not enough on its own either — the graph is
    /// disconnected as well — because a paused `<audio>` with a live
    /// `srcObject` is a state WebKit has been observed to resume by itself.
    private func silencePageForever() {
        pageSilenced = true
        webView?.evaluateJavaScript("window.__probeSilence && window.__probeSilence();",
                                    completionHandler: nil)
    }

    private func measure(label: String,
                         override: AVAudioSession.PortOverride,
                         then next: @escaping () -> Void) {
        do {
            try AVAudioSession.sharedInstance().overrideOutputAudioPort(override)
        } catch {
            Diagnostics.log("[acoustic] \(label): override failed: \(error.localizedDescription)")
        }
        Diagnostics.log("[acoustic] \(label): settling — \(AudioSessionController.shared.snapshot())")
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.settle) {
            _ = self.mic.takeLevelDBFS()
            DispatchQueue.main.asyncAfter(deadline: .now() + Self.window) {
                let level = self.mic.takeLevelDBFS()
                Diagnostics.log(String(format: "[acoustic] %@: mic heard %.1f dBFS over %.0fs — route %@",
                                       label, level, Self.window,
                                       AudioSessionController.shared.routeDescription()))
                next()
            }
        }
    }
}

// MARK: - the mode matrix's page

extension RouteProbeViewController {

    /// The page the matrix runs against, and it is deliberately not the page
    /// above.
    ///
    /// Two things it has to get right:
    ///
    /// - **The sound has to leave by the production path.** The real app's
    ///   replies arrive as a WebRTC remote track attached to an `<audio>`
    ///   element with a silent gain graph beside it, and WebKit does not
    ///   necessarily give a `MediaStream` element the same audio session it
    ///   gives a plain file. So the chirp goes over a loopback
    ///   `RTCPeerConnection` rather than out of an `<audio src>`, and any
    ///   conclusion about routing is then a conclusion about the real thing.
    /// - **The signal has to be gated without stopping playback.** Starting
    ///   and stopping an element is a route event; it also produces a
    ///   transient that lands inside a measurement window. So the element
    ///   plays continuously for the whole run and `__probeTone` moves a gain
    ///   node at the far end of the wire instead. "Tone off" is digital
    ///   silence arriving, not playback ending.
    ///
    /// The signal itself is a repeating 300 Hz → 3800 Hz sweep with a short
    /// gap, not a steady tone. A steady 440 Hz tone is exactly what a noise
    /// suppressor is built to remove, and AUVoiceIO does noise suppression as
    /// well as echo cancellation — measuring the canceller with a signal the
    /// suppressor eats would report a suppression figure that has little to
    /// do with echo. A sweep is non-stationary, so the suppressor cannot
    /// learn it, and broadband, so the canceller is scored across the band
    /// rather than at one frequency where it might happen to be excellent.
    fileprivate static let matrixPage = #"""
<!doctype html>
<html><head><meta charset="utf-8"><title>Ginu mode matrix</title></head>
<body style="background:#050505;color:#999;font:12px -apple-system">
<div id="out">mode matrix</div>
<script>
(function () {
  'use strict';

  function post(msg) {
    try { window.webkit.messageHandlers.voriNative.postMessage(msg); } catch (e) {}
  }
  function stage(name, detail) {
    var el = document.getElementById('out');
    if (el) { el.textContent = name + ' ' + (detail || ''); }
    post({ type: 'stage', name: name, detail: detail ? String(detail) : '' });
  }
  function say(m) { post({ type: 'log', message: String(m) }); }

  var ctx = null, toneGain = null, playEl = null, pcB = null;

  // A 400 ms frame: 300 ms sweeping 300 Hz to 3800 Hz, then 100 ms of
  // silence. Looped. Phase is accumulated rather than computed from t, so
  // the sweep has no discontinuities to alias on.
  function chirpBuffer(context) {
    var rate = context.sampleRate;
    var sweep = Math.floor(rate * 0.3);
    var total = Math.floor(rate * 0.4);
    var buf = context.createBuffer(1, total, rate);
    var d = buf.getChannelData(0);
    var phase = 0;
    for (var i = 0; i < sweep; i++) {
      var f = 300 + (3800 - 300) * (i / sweep);
      phase += 2 * Math.PI * f / rate;
      // A short raised-cosine at each end, so the loop point is not a click.
      var env = 1;
      var edge = Math.floor(rate * 0.005);
      if (i < edge) { env = i / edge; }
      else if (i > sweep - edge) { env = (sweep - i) / edge; }
      d[i] = Math.sin(phase) * 0.6 * env;
    }
    return buf;
  }

  function start() {
    var Ctor = window.AudioContext || window.webkitAudioContext;
    ctx = new Ctor();
    var src = ctx.createBufferSource();
    src.buffer = chirpBuffer(ctx);
    src.loop = true;
    toneGain = ctx.createGain();
    toneGain.gain.value = 0;            // silent until the matrix asks
    var dest = ctx.createMediaStreamDestination();
    src.connect(toneGain); toneGain.connect(dest); src.start();
    ctx.resume();

    var a = new RTCPeerConnection();
    var b = new RTCPeerConnection();
    pcB = b;
    a.onicecandidate = function (e) { if (e.candidate) { b.addIceCandidate(e.candidate); } };
    b.onicecandidate = function (e) { if (e.candidate) { a.addIceCandidate(e.candidate); } };

    var inbound = new Promise(function (resolve) {
      b.ontrack = function (e) { resolve(e.streams[0] || new MediaStream([e.track])); };
    });
    a.addTrack(dest.stream.getAudioTracks()[0], dest.stream);

    return a.createOffer()
      .then(function (o) { return a.setLocalDescription(o); })
      .then(function () { return b.setRemoteDescription(a.localDescription); })
      .then(function () { return b.createAnswer(); })
      .then(function (ans) { return b.setLocalDescription(ans); })
      .then(function () { return a.setRemoteDescription(b.localDescription); })
      .then(function () { return inbound; })
      .then(function (stream) {
        var el = new Audio();
        el.autoplay = true;
        el.volume = 1;
        el.srcObject = stream;
        document.body.appendChild(el);
        playEl = el;
        // The silent gain graph rtc.ts builds beside the element on iOS.
        try {
          var pctx = new Ctor();
          var g = pctx.createGain();
          g.gain.value = 0;
          pctx.createMediaStreamSource(stream).connect(g);
          g.connect(pctx.destination);
          pctx.resume();
        } catch (e) { say('no playback graph: ' + e); }
        return el.play();
      });
  }

  // The matrix's one control. Ramped rather than stepped: an instantaneous
  // gain change is a click, and a click is broadband energy arriving in a
  // measurement window that has not settled yet.
  //
  // It reports on every call, and the report is not decoration. The matrix's
  // first run came back with the tone level equal to the noise floor in all
  // six rows, which has two possible causes that look identical in a results
  // table — the tone never started, or it never stopped. The two are told
  // apart here: `ctxState` and `ctxTime` say whether the graph is still
  // rendering at all (the audio-session churn this experiment causes is
  // exactly the kind of thing that suspends a WebKit AudioContext and never
  // resumes it), and `elPaused` says whether the far end is still playing.
  window.__probeTone = function (on) {
    if (!toneGain || !ctx) { say('probeTone(' + on + ') IGNORED — graph not built yet'); return; }
    // Resume unconditionally: a context suspended by an interruption renders
    // nothing, and a gain ramp scheduled on a stopped clock never arrives.
    if (ctx.state !== 'running') { try { ctx.resume(); } catch (e) {} }
    var now = ctx.currentTime;
    toneGain.gain.cancelScheduledValues(now);
    toneGain.gain.setValueAtTime(toneGain.gain.value, now);
    toneGain.gain.linearRampToValueAtTime(on ? 1 : 0, now + 0.05);
    say('probeTone(' + on + ') ctxState=' + ctx.state + ' ctxTime=' + now.toFixed(2) +
        ' gain=' + toneGain.gain.value.toFixed(2) +
        ' elPaused=' + (playEl ? playEl.paused : 'no-element') +
        ' elReady=' + (playEl ? playEl.readyState : '-') +
        ' pcState=' + (pcB ? pcB.connectionState : '-'));
  };

  // Phase 3 calls this once and the page makes no sound for the rest of the
  // run. Belt and braces on purpose: the gain node is zeroed AND disconnected
  // AND the element is muted AND paused, because the failure being closed off
  // here is a gate that reported success and left the tone playing.
  window.__probeSilence = function () {
    try { if (toneGain) { toneGain.gain.value = 0; toneGain.disconnect(); } } catch (e) {}
    try { if (playEl) { playEl.volume = 0; playEl.muted = true; playEl.pause(); } } catch (e) {}
    say('page silenced for the acoustic phase');
  };

  stage('matrix_page_loaded');
  // The microphone first, because the bridge's `micstart` is what makes the
  // native engine exist at all, and every reading comes from its tap.
  navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true }
  }).then(function () {
    stage('matrix_mic_ready');
    return start();
  }).then(function () {
    stage('matrix_ready');
  }).catch(function (e) {
    stage('matrix_setup_failed', (e && e.message) || e);
  });
})();
</script>
</body></html>
"""#
}

// MARK: - the page

extension RouteProbeViewController {

    /// Deliberately not a file in the bundle: the page must come from the
    /// paired https origin to be a secure context, and `loadSimulatedRequest`
    /// can only be handed a string.
    fileprivate static let page = #"""
<!doctype html>
<html><head><meta charset="utf-8"><title>Ginu route probe</title></head>
<body style="background:#050505;color:#999;font:12px -apple-system">
<div id="out">route probe</div>
<script>
(function () {
  'use strict';

  function post(msg) {
    try { window.webkit.messageHandlers.voriNative.postMessage(msg); } catch (e) {}
  }
  function stage(name, detail) {
    var el = document.getElementById('out');
    if (el) { el.textContent = name + ' ' + (detail || ''); }
    post({ type: 'stage', name: name, detail: detail ? String(detail) : '' });
  }
  function say(m) { post({ type: 'log', message: String(m) }); }
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  // A second of 440 Hz as a 16-bit WAV, looped by the element. Generated
  // rather than bundled so the probe carries no assets.
  function toneWav(freq, seconds, rate) {
    var n = Math.floor(rate * seconds);
    var buf = new ArrayBuffer(44 + n * 2);
    var view = new DataView(buf);
    function str(off, s) { for (var i = 0; i < s.length; i++) { view.setUint8(off + i, s.charCodeAt(i)); } }
    str(0, 'RIFF'); view.setUint32(4, 36 + n * 2, true); str(8, 'WAVE');
    str(12, 'fmt '); view.setUint32(16, 16, true); view.setUint16(20, 1, true);
    view.setUint16(22, 1, true); view.setUint32(24, rate, true);
    view.setUint32(28, rate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
    str(36, 'data'); view.setUint32(40, n * 2, true);
    for (var i = 0; i < n; i++) {
      view.setInt16(44 + i * 2, Math.round(Math.sin(2 * Math.PI * freq * i / rate) * 12000), true);
    }
    return new Blob([buf], { type: 'audio/wav' });
  }

  var micStream = null;
  var toneCtx = null;
  var playbackCtx = null;

  function step1PlainMedia() {
    stage('plain_media_start');
    var el = new Audio();
    el.loop = true;
    el.autoplay = true;
    el.src = URL.createObjectURL(toneWav(440, 1, 44100));
    document.body.appendChild(el);
    return el.play().then(function () {
      stage('plain_media_playing');
      return wait(4000);
    }, function (e) {
      stage('plain_media_play_failed', e && e.name);
      return wait(1000);
    }).then(function () {
      stage('plain_media_4s');
      el.pause();
      el.remove();
      return wait(1500);
    }).then(function () {
      stage('plain_media_stopped');
    });
  }

  function step2Microphone() {
    stage('gum_about_to_call');
    // The same constraints micHold.ts asks for, so the bridge and the
    // native engine take the same path they take in a real session.
    return navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true }
    }).then(function (s) {
      micStream = s;
      stage('gum_resolved', s.getAudioTracks().length + ' track(s)');
      return wait(3000);
    }).then(function () {
      stage('mic_3s');
      watchMicHealth();
    }, function (e) {
      stage('gum_failed', e && e.name);
    });
  }

  // Whether the page still HAS a working microphone, reported from the page
  // because the app cannot see this: `muted` on a capture track is the flag
  // iOS raises when it takes capture away from the web content process, and
  // the level says whether anything is actually arriving. Watched because
  // the app now re-activates its own audio session underneath this — a
  // recovery that silently cost the page its microphone would be a bad
  // trade, and this is the line that would show it.
  function watchMicHealth() {
    if (!micStream) { return; }
    var track = micStream.getAudioTracks()[0];
    if (!track) { return; }
    var meter = null;
    try {
      var Ctor = window.AudioContext || window.webkitAudioContext;
      var ctx = new Ctor();
      var analyser = ctx.createAnalyser();
      analyser.fftSize = 2048;
      ctx.createMediaStreamSource(micStream).connect(analyser);
      ctx.resume();
      meter = { ctx: ctx, analyser: analyser, buf: new Float32Array(analyser.fftSize) };
    } catch (e) { say('no mic meter: ' + e); }

    setInterval(function () {
      var level = 'n/a';
      if (meter) {
        meter.analyser.getFloatTimeDomainData(meter.buf);
        var sum = 0;
        for (var i = 0; i < meter.buf.length; i++) { sum += meter.buf[i] * meter.buf[i]; }
        var rms = Math.sqrt(sum / meter.buf.length);
        level = rms > 0 ? (20 * Math.log10(rms)).toFixed(1) + ' dBFS' : 'silent';
      }
      say('page mic: ' + track.readyState + ', muted=' + track.muted +
          ', enabled=' + track.enabled + ', level ' + level);
    }, 2000);
  }

  // A loopback peer connection: a real inbound MediaStreamTrack, gathered
  // and negotiated for real, with nothing but this phone involved.
  function step3PeerConnection() {
    stage('pc_start');
    var Ctor = window.AudioContext || window.webkitAudioContext;
    toneCtx = new Ctor();
    var osc = toneCtx.createOscillator();
    var gain = toneCtx.createGain();
    var dest = toneCtx.createMediaStreamDestination();
    osc.frequency.value = 440;
    gain.gain.value = 0.5;
    osc.connect(gain); gain.connect(dest); osc.start();
    toneCtx.resume();

    var a = new RTCPeerConnection();
    var b = new RTCPeerConnection();
    a.onicecandidate = function (e) { if (e.candidate) { b.addIceCandidate(e.candidate); } };
    b.onicecandidate = function (e) { if (e.candidate) { a.addIceCandidate(e.candidate); } };

    var inbound = new Promise(function (resolve) {
      b.ontrack = function (e) { resolve(e.streams[0] || new MediaStream([e.track])); };
    });
    var connected = new Promise(function (resolve) {
      b.onconnectionstatechange = function () {
        stage('pc_state', b.connectionState);
        if (b.connectionState === 'connected') { resolve(); }
      };
    });

    a.addTrack(dest.stream.getAudioTracks()[0], dest.stream);
    // The real session also SENDS the microphone. Sending is not rendering,
    // but it is the configuration the transceiver actually has in
    // production, so the probe has it too.
    if (micStream && micStream.getAudioTracks()[0]) {
      try { a.addTrack(micStream.getAudioTracks()[0], micStream); } catch (e) { say('could not send mic: ' + e); }
    }

    return a.createOffer().then(function (offer) {
      return a.setLocalDescription(offer);
    }).then(function () {
      return b.setRemoteDescription(a.localDescription);
    }).then(function () {
      return b.createAnswer();
    }).then(function (answer) {
      return b.setLocalDescription(answer);
    }).then(function () {
      return a.setRemoteDescription(b.localDescription);
    }).then(function () {
      stage('pc_negotiated');
      return Promise.race([connected, wait(8000)]);
    }).then(function () {
      stage('pc_connected', b.connectionState);
      return Promise.race([inbound, wait(4000).then(function () { return null; })]);
    });
  }

  function step4RemoteTrack(stream) {
    if (!stream) { stage('remote_track_missing'); return Promise.resolve(); }
    stage('remote_track_arrived');
    var el = new Audio();
    el.autoplay = true;
    el.srcObject = stream;
    document.body.appendChild(el);
    stage('remote_track_attached');

    // The silent gain graph rtc.ts builds beside the element on native iOS.
    // It renders nothing audible; it is here because it is there.
    try {
      var Ctor = window.AudioContext || window.webkitAudioContext;
      playbackCtx = new Ctor();
      var g = playbackCtx.createGain();
      g.gain.value = 0;
      playbackCtx.createMediaStreamSource(stream).connect(g);
      g.connect(playbackCtx.destination);
      playbackCtx.resume();
      stage('playback_graph_built');
    } catch (e) {
      stage('playback_graph_failed', e && e.name);
    }

    return el.play().then(function () {
      stage('remote_playing');
    }, function (e) {
      stage('remote_play_failed', e && e.name);
    }).then(function () {
      var marks = [2000, 3000, 5000, 5000, 5000, 10000];
      var elapsed = 0;
      return marks.reduce(function (chain, ms) {
        return chain.then(function () {
          return wait(ms).then(function () {
            elapsed += ms;
            stage('remote_playing_plus_' + (elapsed / 1000) + 's');
          });
        });
      }, Promise.resolve());
    });
  }

  stage('page_loaded');
  step1PlainMedia()
    .then(step2Microphone)
    .then(step3PeerConnection)
    .then(step4RemoteTrack)
    .then(function () { stage('probe_done'); })
    .catch(function (e) { stage('probe_failed', (e && e.message) || e); });
})();
</script>
</body></html>
"""#
}

// MARK: - the bridge

extension RouteProbeViewController: WKScriptMessageHandler {

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any],
              let type = body["type"] as? String else { return }

        switch type {
        case "stage":
            let name = body["name"] as? String ?? "?"
            let detail = body["detail"] as? String ?? ""
            AudioSessionController.shared.logSnapshot("stage \(name)\(detail.isEmpty ? "" : " (\(detail))")")
            // Five seconds after the sound starts, not at the instant it
            // does: whatever WebKit is going to do to the route on the way
            // into playback should have happened before anything here tries
            // to undo it. The two experiments are exclusive — the acoustic
            // one moves the override on purpose, which is exactly what the
            // reassert one is trying to observe.
            if name == "remote_playing_plus_5s" {
                if RouteProbe.isAcoustic { runAcousticAB() } else { runReassert() }
            }
            // The matrix waits for the whole production path to be up — the
            // microphone bridged, the loopback negotiated, the remote track
            // attached and playing — because a row measured while any of that
            // was still assembling would be measuring the assembly.
            if name == "matrix_ready" { runModeMatrix() }

        case "micstart":
            let mode = body["mode"] as? String ?? "?"
            Diagnostics.log("probe: page asked for the native microphone (\(mode))")
            mic.start(webView: webView)

        case "log":
            if let text = body["message"] as? String { Diagnostics.log("probe page: \(text)") }

        case "contextstate":
            if let state = body["state"] as? String { Diagnostics.log("probe page: context → \(state)") }

        default:
            break
        }
    }
}

extension RouteProbeViewController: WKUIDelegate {

    func webView(_ webView: WKWebView,
                 requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        decisionHandler(.grant)
    }
}
