import AVFoundation
import UIKit
import WebKit

protocol SessionViewControllerDelegate: AnyObject {
    func sessionViewControllerDidRequestRescan(_ controller: SessionViewController)
}

/// The session: a pinned web view over a live audio session.
///
/// Two things it must do that a browser tab does not. The viewport does not
/// move — no scrolling, no bounce, no zoom, no inset games — because the
/// page is a fixed-layout app and every pixel of drift is a thing to fix by
/// hand at a traffic light. And the microphone does not stop when the screen
/// does, which is what `MicBridge` and `AudioSessionController` are for.
final class SessionViewController: UIViewController {

    weak var delegate: SessionViewControllerDelegate?

    /// Mutable because the token is spent: once the page reports a
    /// credential of its own, every later load must be the bare `/r`.
    private var pairing: Pairing
    private var webView: WKWebView!
    private let mic = MicBridge()
    private let handle = UIButton(type: .system)
    private var errorView: UIView?
    private let loader = PageLoaderView()
    private var heartbeats = 0
    private var tokenSpent = false

    /// Wall time of the last "heartbeat" script message, and the native
    /// clock that watches it. Everything else that judges the page's
    /// liveness — `CaptureMonitor` included — is only ever fed *by* a
    /// heartbeat, so none of it can notice the page has stopped sending
    /// them: a frozen WKWebView WebContent process (screen lock suspends it) just stops
    /// calling in, and `CaptureMonitor` sits on its last verdict, `.live`,
    /// forever. This timer is the one thing in the app clocked by the
    /// system instead of the page, so it is the one thing that can tell a
    /// quiet page from a dead one.
    private var lastHeartbeatAt = Date()
    private var livenessTimer: Timer?
    private var pageFrozenReported = false
    /// Heartbeats land every 1s (`NativeMicScript.swift`); a few missed in a
    /// row is a real freeze, not scheduling jitter under load.
    private static let pageFreezeThreshold: TimeInterval = 6

    /// The liveness watch. Fed one sample per page heartbeat, and the only
    /// thing allowed to say whether audio is really moving — see
    /// `CaptureHealth` for why `isRunning` and the system's orange dot are
    /// both unreliable witnesses.
    private var monitor = CaptureMonitor()
    private var health = CaptureHealth.idle
    private var handleWidth: NSLayoutConstraint?
    /// Repairs are asked for at most this often, so a stall that takes a few
    /// seconds to clear is not answered with a rebuild every second.
    private static let repairInterval: TimeInterval = 3
    private var lastRepair = Date.distantPast

    /// The page background (`theme-color` in vori-web's index.html), so the
    /// safe-area margins read as part of the app rather than as a letterbox.
    private static let pageBackground = UIColor(red: 5.0 / 255, green: 5.0 / 255, blue: 5.0 / 255, alpha: 1)

    init(pairing: Pairing) {
        self.pairing = pairing
        super.init(nibName: nil, bundle: nil)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) is not used — this app has no storyboards")
    }

    deinit {
        livenessTimer?.invalidate()
        NotificationCenter.default.removeObserver(self)
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "voriNative")
        mic.release()
        NowPlaying.shared.end()
        AudioSessionController.shared.deactivate()
        UIApplication.shared.isIdleTimerDisabled = false
    }

    // MARK: - lifecycle

    override func viewDidLoad() {
        super.viewDidLoad()
        overrideUserInterfaceStyle = .dark
        view.backgroundColor = Self.pageBackground

        buildHandle()
        buildWebView()
        observeLifecycle()

        AudioSessionController.shared.onInterruptionEnded = { [weak self] in
            guard let self = self else { return }
            self.mic.requestRestart(reason: "interruption ended")
            // The engine is only half of it. The page's own AudioContext is
            // interrupted by the same event and nothing used to bring it
            // back, which is what took the speaker down with the
            // microphone.
            self.resumePageAudio("interruption ended")
            self.reportNativeAudioSession()
        }
        AudioSessionController.shared.onRouteChange = { [weak self] reason in
            self?.mic.requestRestart(reason: reason)
            self?.reportNativeAudioSession()
        }
        NowPlaying.shared.onMuteChanged = { [weak self] muted in
            self?.applyMute(muted)
        }
        mic.onRebuilt = { [weak self] in
            // Fresh engine, fresh counters. Judging it on the frozen numbers
            // of the thing it replaced would rebuild it again immediately.
            self?.monitor.reset()
        }

        AudioSessionController.shared.activate()
        AudioSessionController.shared.requestMicrophonePermission()
        NowPlaying.shared.begin()
        refreshHandle()

        lastHeartbeatAt = Date()
        livenessTimer = Timer.scheduledTimer(withTimeInterval: Self.pageFreezeThreshold,
                                             repeats: true) { [weak self] _ in
            self?.checkPageLiveness()
        }

        // Matches vori-web's `holdWakeLock()` (rtc.ts): the screen must not
        // sleep for the life of the session, because the microphone dies
        // with it. The web version auto-releases on backgrounding and
        // reacquires on return; `didEnterBackground`/`willEnterForeground`
        // below do the same job for `isIdleTimerDisabled`.
        UIApplication.shared.isIdleTimerDisabled = true

        let url = pairing.sessionURL
        Diagnostics.log("opening \(url.absoluteString)")
        loader.begin()
        webView.load(URLRequest(url: url))
    }

    override var prefersStatusBarHidden: Bool { false }

    override var preferredStatusBarStyle: UIStatusBarStyle { .lightContent }

    // MARK: - the web view

    private func buildWebView() {
        let controller = WKUserContentController()
        controller.addUserScript(WKUserScript(source: NativeMicScript.source(enabled: Preferences.nativeMicEnabled),
                                              injectionTime: .atDocumentStart,
                                              forMainFrameOnly: true))
        controller.addUserScript(WKUserScript(source: Self.viewportScript,
                                              injectionTime: .atDocumentEnd,
                                              forMainFrameOnly: true))
        controller.add(WeakScriptMessageHandler(target: self), name: "voriNative")

        let configuration = WKWebViewConfiguration()
        configuration.userContentController = controller
        // Without these two, media inside a WKWebView either refuses to play
        // or demands a tap for every element.
        configuration.allowsInlineMediaPlayback = true
        configuration.mediaTypesRequiringUserActionForPlayback = []
        // Persistent by default, and it must stay that way: the pairing
        // credential the page rejoins with lives in this origin's local
        // storage. A non-persistent store would ask for the passcode every
        // single morning.
        configuration.websiteDataStore = .default()
        configuration.defaultWebpagePreferences.allowsContentJavaScript = true

        webView = WKWebView(frame: .zero, configuration: configuration)
        webView.uiDelegate = self
        webView.navigationDelegate = self
        webView.translatesAutoresizingMaskIntoConstraints = false
        webView.backgroundColor = Self.pageBackground
        webView.isOpaque = false
        webView.allowsBackForwardNavigationGestures = false
        webView.allowsLinkPreview = false
        // Safari on the Mac can attach to this over the cable, which is the
        // only console a phone in a pocket has.
        webView.isInspectable = true

        let scroll = webView.scrollView
        scroll.isScrollEnabled = false
        scroll.bounces = false
        scroll.alwaysBounceVertical = false
        scroll.alwaysBounceHorizontal = false
        scroll.bouncesZoom = false
        scroll.minimumZoomScale = 1
        scroll.maximumZoomScale = 1
        scroll.pinchGestureRecognizer?.isEnabled = false
        scroll.contentInsetAdjustmentBehavior = .never
        scroll.showsVerticalScrollIndicator = false
        scroll.showsHorizontalScrollIndicator = false

        view.addSubview(webView)
        NSLayoutConstraint.activate([
            webView.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
            webView.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor),
            // The handle owns the home-indicator strip; the web view stops
            // exactly where it starts, which on a Face ID phone is the safe
            // area's own bottom edge and on a home-button phone is 34pt above
            // it. Either way nothing overlaps and nothing scrolls.
            webView.bottomAnchor.constraint(equalTo: handle.topAnchor),
        ])
        loader.attach(to: webView)
        // The session has its own error panel (Try again / Settings); the
        // loader only covers the wait, so it steps aside on failure.
    }

    /// Belt and braces on the pinning: the scroll view settings stop the
    /// gesture, this stops the page ever being laid out wider than the
    /// screen in the first place.
    private static let viewportScript = """
    (function () {
      var meta = document.querySelector('meta[name="viewport"]');
      if (!meta) {
        meta = document.createElement('meta');
        meta.setAttribute('name', 'viewport');
        document.head.appendChild(meta);
      }
      meta.setAttribute('content',
        'width=device-width, initial-scale=1, maximum-scale=1, minimum-scale=1, user-scalable=no, viewport-fit=cover');
      var style = document.createElement('style');
      style.textContent = 'html,body{overflow:hidden !important;overscroll-behavior:none !important;touch-action:pan-x pan-y !important;}';
      document.head.appendChild(style);
    })();
    """

    // MARK: - the handle

    /// The one piece of native chrome, and it lives in the home-indicator
    /// strip below the safe area where the page never draws. Tapping it is
    /// how you reach mute, the microphone setting, a reload and a rescan
    /// without putting a floating button over the conversation.
    ///
    /// It is also the app's honesty about audio. iOS's orange dot means "an
    /// audio session is recording", which stayed lit through
    /// two entire sessions in which nothing reached the Mac. This says what
    /// the dot cannot: whether the frames are actually arriving. It is
    /// deliberately quiet when they are — a badge that talks when nothing is
    /// wrong is a badge nobody reads — and it goes red, and wide, when they
    /// are not.
    private func buildHandle() {
        handle.translatesAutoresizingMaskIntoConstraints = false
        handle.setTitle(CaptureHealth.idle.indicatorTitle, for: .normal)
        handle.titleLabel?.font = UIFont.preferredFont(forTextStyle: .caption2)
        handle.titleLabel?.lineBreakMode = .byTruncatingTail
        handle.setTitleColor(Self.quiet, for: .normal)
        handle.layer.cornerRadius = 11
        handle.addTarget(self, action: #selector(openControls), for: .touchUpInside)
        view.addSubview(handle)
        Glass.observe(self, #selector(refreshHandle))

        let width = handle.widthAnchor.constraint(equalToConstant: 120)
        // Beats the bottom-edge constraint if a long label ever needs more
        // room than the screen has, rather than breaking the layout.
        width.priority = .defaultHigh
        handleWidth = width

        NSLayoutConstraint.activate([
            handle.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            handle.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            handle.heightAnchor.constraint(equalToConstant: 34),
            width,
            handle.widthAnchor.constraint(lessThanOrEqualTo: view.widthAnchor, constant: -24),
        ])
    }

    /// Widened for the states that have something to say, because a
    /// truncated warning is not a warning.
    ///
    /// On iOS 26 a state with something to say also gets a glass capsule, tinted for a fault;
    /// the quiet states stay bare text, because that quiet is the point. With glass off
    /// (below 26, Reduce Transparency, Increase Contrast) it is the solid red wash it always was.
    @objc private func refreshHandle() {
        handleWidth?.constant = health == .idle || health == .live ? 120 : 260
        let colour = health.severity.alertColour ?? Self.quiet
        let faultWash = UIColor(red: 0.55, green: 0.13, blue: 0.11, alpha: 0.28)
        guard #available(iOS 26, *) else {
            handle.setTitle(health.indicatorTitle, for: .normal)
            handle.setTitleColor(colour, for: .normal)
            handle.backgroundColor = health.severity == .fault ? faultWash : .clear
            return
        }
        let speaks = health.severity != .normal
        var config: UIButton.Configuration
        var foreground = colour
        if Glass.isOn && speaks {
            if health.severity == .fault {
                // Red glass, and cream on it: the alert red on a red tint would not read.
                handle.tintColor = UIColor(red: 0.55, green: 0.13, blue: 0.11, alpha: 1)
                config = .prominentGlass()
                foreground = GinuTheme.cream
            } else {
                config = .glass()
            }
        } else {
            config = .plain()
            config.background.backgroundColor = health.severity == .fault ? faultWash : .clear
        }
        config.cornerStyle = .capsule
        config.title = health.indicatorTitle
        config.baseForegroundColor = foreground
        config.titleLineBreakMode = .byTruncatingTail
        config.titleTextAttributesTransformer = UIConfigurationTextAttributesTransformer { attributes in
            var attributes = attributes
            attributes.font = UIFont.preferredFont(forTextStyle: .caption2)
            return attributes
        }
        config.contentInsets = NSDirectionalEdgeInsets(top: 0, leading: 12, bottom: 0, trailing: 12)
        handle.configuration = config
    }

    /// The handle when there is nothing to say: legible if you look for it,
    /// invisible if you are not.
    private static let quiet = UIColor(white: 0.45, alpha: 1)

    @objc private func openControls() {
        let controls = ControlsViewController(state: ControlsViewController.State(
            origin: pairing.origin.absoluteString,
            nativeMicEnabled: Preferences.nativeMicEnabled,
            micMode: mic.isRunning ? (mic.voiceProcessing ? "native, voice-processed" : "native") : "WebKit",
            buffersDelivered: mic.buffersDelivered,
            captureRate: mic.captureRate,
            route: AudioSessionController.shared.routeDescription(),
            health: health,
            muted: NowPlaying.shared.isMuted))
        controls.onToggleNativeMic = { [weak self] enabled in
            Preferences.nativeMicEnabled = enabled
            self?.webView.evaluateJavaScript("window.__voriNative && window.__voriNative.setEnabled(\(enabled));",
                                             completionHandler: nil)
            Diagnostics.log("native microphone preference: \(enabled) — reload to apply")
        }
        controls.onToggleMute = { [weak self] muted in
            NowPlaying.shared.setMuted(muted)
            self?.refreshHandle()
        }
        controls.onReload = { [weak self] in
            self?.reload()
        }
        controls.onRescan = { [weak self] in
            guard let self = self else { return }
            self.delegate?.sessionViewControllerDidRequestRescan(self)
        }
        if let sheet = controls.sheetPresentationController {
            sheet.detents = [.medium(), .large()]
            sheet.prefersGrabberVisible = true
        }
        present(controls, animated: true)
    }

    private func reload() {
        dismissError()
        loader.begin()
        Diagnostics.log("reloading \(pairing.sessionURL.absoluteString)")
        webView.load(URLRequest(url: pairing.sessionURL))
    }

    // MARK: - mute

    private func applyMute(_ muted: Bool) {
        mic.isMuted = muted
        webView.evaluateJavaScript("window.__voriNative && window.__voriNative.setMuted(\(muted));",
                                   completionHandler: nil)
        // The monitor would get here on its own a second from now. Tapping
        // mute and watching the label not change for a second reads as a
        // control that did not work, so the two healthy states swap at once
        // and everything else waits for the evidence.
        if muted, health == .live { health = .muted }
        if !muted, health == .muted { health = .live }
        refreshHandle()
    }

    // MARK: - app lifecycle

    private func observeLifecycle() {
        NotificationCenter.default.addObserver(self,
                                               selector: #selector(didEnterBackground),
                                               name: UIApplication.didEnterBackgroundNotification,
                                               object: nil)
        NotificationCenter.default.addObserver(self,
                                               selector: #selector(willEnterForeground),
                                               name: UIApplication.willEnterForegroundNotification,
                                               object: nil)
        // The screen locking and the app backgrounding are NOT the same
        // event — they fail differently (lock
        // often keeps working, backgrounding to the app switcher does not)
        // — and `didEnterBackground` alone cannot tell them apart, because
        // both eventually deliver it. Data-protection availability is the
        // one system signal that fires on the lock/unlock specifically,
        // independent of foreground/background: see `screenWillLock` below.
        NotificationCenter.default.addObserver(self,
                                               selector: #selector(screenWillLock),
                                               name: UIApplication.protectedDataWillBecomeUnavailableNotification,
                                               object: nil)
        NotificationCenter.default.addObserver(self,
                                               selector: #selector(screenDidUnlock),
                                               name: UIApplication.protectedDataDidBecomeAvailableNotification,
                                               object: nil)
    }

    @objc private func didEnterBackground() {
        // Backgrounding without an active session is how the app gets
        // suspended, and a suspended app's engine cannot be started again
        // from the background — `avfaudio error 2003329396`, over and over,
        // measured in a run whose background line read
        // `audio session active: false`. The `audio` background mode is only
        // a permission; the active session is what spends it.
        mic.appIsForeground = false
        // The system already stops honouring `isIdleTimerDisabled` once the
        // app is backgrounded, but clearing it here keeps native state
        // truthful and matches the web wake lock, which the browser itself
        // releases on backgrounding.
        UIApplication.shared.isIdleTimerDisabled = false
        AudioSessionController.shared.ensureActive()
        // The pair of numbers either side of a screen-off is the whole
        // diagnosis: if `buffersDelivered` moved while the app was away, the
        // microphone survived the lock screen.
        Diagnostics.log("→ background (buffers delivered: \(mic.buffersDelivered), audio session active: \(AudioSessionController.shared.isActive))")
        // WebKit publishes now-playing info of its own for whatever the page
        // is playing; the last writer wins and it should be us.
        NowPlaying.shared.publish()
        reportNativeLifecycle("native_app_background")
        reportNativeAudioSession()
    }

    @objc private func willEnterForeground() {
        let delivered = mic.buffersDelivered
        mic.appIsForeground = true
        // The session is still live — re-arm the same way the web page's
        // `onVisibility` reacquires its wake lock on return.
        UIApplication.shared.isIdleTimerDisabled = true
        Diagnostics.log("← foreground (buffers delivered: \(delivered))")
        NowPlaying.shared.publish()
        reportNativeLifecycle("native_app_foreground")
        // A context iOS suspended or interrupted while the app was away
        // renders nothing, and nothing is exactly what the page would then
        // send — in both directions, because an interrupted context is the
        // page's speaker as well as its microphone.
        resumePageAudio("foreground")
        // The session itself may have been taken from us while we were gone.
        AudioSessionController.shared.ensureActive()
        reportNativeAudioSession()

        // Do not trust whatever state survived the background. The app came
        // back to the foreground with `isRunning` still true, the audio
        // session still active, and a frame counter that had not moved for
        // forty seconds and never moved again. Ask, then check.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { [weak self] in
            guard let self = self, self.mic.wantsCapture else { return }
            if !self.mic.isRunning {
                Diagnostics.log("foreground: capture was not running — rebuilding")
                self.mic.requestRestart(reason: "foreground return")
            } else if self.mic.buffersDelivered == delivered {
                Diagnostics.log("foreground: no buffers since the return — rebuilding")
                self.mic.requestRestart(reason: "foreground return, nothing delivered")
            }
        }
    }

    /// Fires the instant the device locks, whether or not the app is the
    /// one on screen — protected-data availability tracks the lock, not
    /// this app's foreground state, which is exactly why it is the
    /// disambiguator `didEnterBackground` cannot be.
    @objc private func screenWillLock() {
        Diagnostics.log("→ screen locked (buffers delivered: \(mic.buffersDelivered))")
        reportNativeLifecycle("native_screen_locked")
    }

    @objc private func screenDidUnlock() {
        Diagnostics.log("← screen unlocked (buffers delivered: \(mic.buffersDelivered))")
        reportNativeLifecycle("native_screen_unlocked")
        reportNativeAudioSession()
    }

    // MARK: - keeping the audio path honest

    private func resumePageAudio(_ reason: String) {
        webView.evaluateJavaScript("window.__voriNative && window.__voriNative.resumeAudio('\(reason)');",
                                   completionHandler: nil)
    }

    /// The one signal a web page cannot see at all: what `AVAudioSession`
    /// itself believes right now. Handed to the page's `audiotel.ts` buffer
    /// via the bridge it installs at `window.__voriAudiotel` — the same
    /// pattern `NativeMicScript` uses for the microphone side, kept as a
    /// separate global because this is a playback-diagnostics concern, not
    /// a capture one. A no-op wherever `window.__voriAudiotel` does not
    /// exist yet (page not loaded, or this build predates the bridge) —
    /// `evaluateJavaScript`'s own guard clause handles that, not this one.
    private func reportNativeAudioSession() {
        let info: [String: Any] = [
            "category": AVAudioSession.sharedInstance().category.rawValue,
            "mode": AVAudioSession.sharedInstance().mode.rawValue,
            "route": AudioSessionController.shared.routeDescription(),
        ]
        guard let data = try? JSONSerialization.data(withJSONObject: info),
              let json = String(data: data, encoding: .utf8) else { return }
        webView.evaluateJavaScript("window.__voriAudiotel && window.__voriAudiotel.reportNativeSession(\(json));",
                                   completionHandler: nil)
    }

    /// `transition` is always one of the fixed literals above — never text
    /// off the network or the user — so plain interpolation into a
    /// single-quoted JS string literal is safe.
    private func reportNativeLifecycle(_ transition: String) {
        webView.evaluateJavaScript("window.__voriAudiotel && window.__voriAudiotel.reportLifecycle('\(transition)');",
                                   completionHandler: nil)
    }

    /// One page heartbeat, turned into a verdict and — when the verdict is
    /// bad — a repair. This is the net that catches everything the event
    /// handlers miss, including a route change that was suppressed as one of
    /// ours and turned out to be real.
    private func observe(framesIn: Int, contextState: String, fallback: Bool) {
        if fallback != mic.usingDeviceFallback { mic.noteDeviceFallback(active: fallback) }
        let sample = CaptureSample(wantsCapture: mic.wantsCapture,
                                   engineRunning: mic.isRunning,
                                   engineGaveUp: mic.gaveUp,
                                   usingDeviceFallback: mic.usingDeviceFallback,
                                   muted: NowPlaying.shared.isMuted,
                                   buffersDelivered: mic.buffersDelivered,
                                   framesIn: framesIn,
                                   contextState: contextState)
        let verdict = monitor.observe(sample)
        if verdict != health {
            health = verdict
            Diagnostics.log("capture health: \(verdict.explanation)")
            refreshHandle()
        }
        if verdict == .live || verdict == .muted { mic.noteHealthy() }
        repair(verdict)
    }

    /// Fires every `pageFreezeThreshold` seconds. Compares wall time, not
    /// heartbeat contents — a frozen page cannot run the timer that would
    /// send a heartbeat in the first place, so this is deliberately the one
    /// check in the file that needs nothing at all from the page. Reported
    /// once per freeze, not once per tick, so a long lock-screen stretch
    /// logs one line and not one every six seconds.
    private func checkPageLiveness() {
        // Clocked by the system rather than the page, which makes it the
        // only place the session recovery above can be asked from when the
        // WebContent process is frozen and no heartbeats are arriving.
        AudioSessionController.shared.recoverIfInactive(reason: "liveness check")
        let idle = Date().timeIntervalSince(lastHeartbeatAt)
        guard idle >= Self.pageFreezeThreshold else { return }
        guard !pageFrozenReported else { return }
        pageFrozenReported = true
        Diagnostics.log("page frozen: no heartbeat for \(Int(idle))s — WebContent process is likely " +
                        "suspended; capture health last read \(health.explanation)")
    }

    private func repair(_ verdict: CaptureHealth) {
        // Giving up is not a resting place, least of all in the background,
        // which is the whole point of the app. Keep asking; the backoff in
        // `MicBridge` decides how often that really becomes an attempt.
        if verdict == .unavailable { mic.requestRestart(reason: "capture is unavailable") }
        guard case .stalled(let stall) = verdict else { return }
        guard Date().timeIntervalSince(lastRepair) >= Self.repairInterval else { return }
        lastRepair = Date()
        switch stall {
        case .contextNotRunning(let state):
            // The page runs its own bounded ladder; this is the app leaning
            // on it from outside.
            resumePageAudio("stalled in \(state)")
        case .pageNotConsuming:
            // Buffers are arriving and the page is not taking them. Resume
            // first — an interruption that has not yet surfaced in
            // `AudioContext.state` looks exactly like this — then rebuild if
            // the next tick still says the same.
            resumePageAudio("page not consuming")
            mic.requestRestart(reason: "page not consuming")
        case .engineNotDelivering:
            // Gently first. A stopped engine with its tap still installed
            // usually just needs starting again, and a teardown in its place
            // is what could not be undone in the background.
            let reason = "capture delivered nothing for \(CaptureMonitor.frozenTicks)s"
            if !mic.nudge(reason: reason) { mic.requestRestart(reason: reason) }
        }
    }

    // MARK: - errors

    private func showError(_ message: String) {
        dismissError()
        let panel = UIView()
        panel.translatesAutoresizingMaskIntoConstraints = false
        panel.backgroundColor = Self.pageBackground

        let label = UILabel()
        label.translatesAutoresizingMaskIntoConstraints = false
        label.text = message
        label.textColor = UIColor(white: 0.8, alpha: 1)
        label.font = UIFont.preferredFont(forTextStyle: .body)
        label.numberOfLines = 0
        label.textAlignment = .center

        let retryFont = UIFont.preferredFont(forTextStyle: .headline)
        let retry = GlassButton(title: "Try again", style: .prominent, font: retryFont) { button in
            button.setTitle("Try again", for: .normal)
            button.titleLabel?.font = retryFont
            button.setTitleColor(button.tintColor, for: .normal)
        }
        retry.translatesAutoresizingMaskIntoConstraints = false
        retry.addTarget(self, action: #selector(retryTapped), for: .touchUpInside)

        let settingsFont = UIFont.preferredFont(forTextStyle: .subheadline)
        let settings = GlassButton(title: "Settings", style: .regular, font: settingsFont) { button in
            button.setTitle("Settings", for: .normal)
            button.titleLabel?.font = settingsFont
            button.setTitleColor(button.tintColor, for: .normal)
        }
        settings.translatesAutoresizingMaskIntoConstraints = false
        settings.addTarget(self, action: #selector(openControls), for: .touchUpInside)
        if #available(iOS 26, *) {
            NSLayoutConstraint.activate([
                retry.heightAnchor.constraint(equalToConstant: 48),
                retry.widthAnchor.constraint(greaterThanOrEqualToConstant: 160),
                settings.heightAnchor.constraint(equalToConstant: 44),
            ])
        }

        panel.addSubview(label)
        panel.addSubview(retry)
        panel.addSubview(settings)
        view.addSubview(panel)
        errorView = panel

        NSLayoutConstraint.activate([
            panel.topAnchor.constraint(equalTo: view.topAnchor),
            panel.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            panel.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            panel.bottomAnchor.constraint(equalTo: view.bottomAnchor),

            label.centerYAnchor.constraint(equalTo: panel.centerYAnchor, constant: -40),
            label.leadingAnchor.constraint(equalTo: panel.leadingAnchor, constant: 32),
            label.trailingAnchor.constraint(equalTo: panel.trailingAnchor, constant: -32),

            retry.topAnchor.constraint(equalTo: label.bottomAnchor, constant: 24),
            retry.centerXAnchor.constraint(equalTo: panel.centerXAnchor),

            settings.topAnchor.constraint(equalTo: retry.bottomAnchor, constant: 12),
            settings.centerXAnchor.constraint(equalTo: panel.centerXAnchor),
        ])
    }

    private func dismissError() {
        errorView?.removeFromSuperview()
        errorView = nil
    }

    @objc private func retryTapped() {
        reload()
    }
}

// MARK: - WKUIDelegate

extension SessionViewController: WKUIDelegate {

    /// The classic silent failure. Without this, `getUserMedia` inside a
    /// WKWebView fails with nothing useful in the console and the app simply
    /// looks broken. The app has already asked the person for the
    /// microphone through iOS's own prompt; asking again per web origin buys
    /// nothing, so the answer here is yes.
    func webView(_ webView: WKWebView,
                 requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        Diagnostics.log("web capture permission requested (\(type.rawValue)) — granted")
        decisionHandler(.grant)
    }

    /// `window.open` in a shell with one web view has nowhere to go; loading
    /// it in place is the only sane reading.
    func webView(_ webView: WKWebView,
                 createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if navigationAction.targetFrame == nil, let url = navigationAction.request.url {
            webView.load(URLRequest(url: url))
        }
        return nil
    }

    func webView(_ webView: WKWebView,
                 runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping () -> Void) {
        let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "OK", style: .default) { _ in completionHandler() })
        present(alert, animated: true)
    }
}

// MARK: - WKNavigationDelegate

extension SessionViewController: WKNavigationDelegate {

    func webView(_ webView: WKWebView,
                 decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.allow)
            return
        }
        // Anything off the paired origin is a link, not the app. It belongs
        // in Safari, where it cannot take the session's screen away.
        if navigationAction.navigationType == .linkActivated, url.host != pairing.origin.host {
            decisionHandler(.cancel)
            UIApplication.shared.open(url, options: [:], completionHandler: nil)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        dismissError()
        loader.finish()
        Diagnostics.log("page loaded")
        // The bridge only exists once the page's own bundle has run — this
        // is the first moment a report is guaranteed to land rather than be
        // silently swallowed by `window.__voriAudiotel` not existing yet.
        reportNativeAudioSession()
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        Diagnostics.log("navigation failed: \(error.localizedDescription)")
        loader.finish()
        showError("Could not load the Ginu session.\n\n\(error.localizedDescription)")
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        Diagnostics.log("could not reach \(pairing.origin.absoluteString): \(error.localizedDescription)")
        loader.finish()
        showError("Could not reach \(pairing.origin.host ?? "the server").\n\n\(error.localizedDescription)")
    }

    /// The web content process can be killed while the app is backgrounded.
    /// Left alone the view stays blank forever; reloading is the documented
    /// response and the only one that recovers a session.
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        Diagnostics.log("web content process terminated — reloading")
        reload()
    }
}

// MARK: - WKScriptMessageHandler

extension SessionViewController: WKScriptMessageHandler {

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any],
              let type = body["type"] as? String else { return }

        switch type {
        case "micstart":
            let rate = body["sampleRate"] as? Double ?? 0
            let mode = body["mode"] as? String ?? "?"
            Diagnostics.log("page asked for the native microphone (\(mode), page context \(Int(rate)) Hz)")
            AudioSessionController.shared.logSnapshot("page called getUserMedia")
            mic.isMuted = NowPlaying.shared.isMuted
            mic.start(webView: webView)
            AudioSessionController.shared.logSnapshot("native capture started")

        case "micfallback":
            // The page could not build the bridge at all and went to WebKit
            // on its own. Real, unlike the line the app used to print.
            Diagnostics.log("page fell back to WebKit capture — expect the microphone to mute with the screen off")
            mic.noteDeviceFallback(active: true)
            mic.release()

        case "fallbackactive":
            Diagnostics.log("the page is on WebKit's microphone — it will mute with the screen off")
            mic.noteDeviceFallback(active: true)

        case "fallbackpending":
            Diagnostics.log("no bridged track to switch — the next microphone request goes to WebKit")

        case "fallbackleft":
            mic.noteDeviceFallback(active: false)

        case "fallbackfailed":
            let why = body["message"] as? String ?? "?"
            Diagnostics.log("WebKit capture refused as well (\(why)) — there is no microphone")
            mic.noteDeviceFallback(active: false)

        case "contextresumed":
            let from = body["from"] as? String ?? "?"
            let attempts = body["attempts"] as? Int ?? 0
            Diagnostics.log("page audio resumed from \(from) after \(attempts) attempt(s)")

        case "contextstuck":
            let state = body["state"] as? String ?? "?"
            Diagnostics.log("page audio is stuck in \(state) — no microphone and no speaker")

        case "contextstate":
            if let state = body["state"] as? String { Diagnostics.log("page audio context → \(state)") }

        case "log":
            if let text = body["message"] as? String { Diagnostics.log("page: \(text)") }

        // The page's own scanner is about to mount (remote-android bug, :
        // Android's WebView has no CAMERA permission, so its page-side scanner
        // is a black box there). This WebView's camera grant
        // (`requestMediaCapturePermissionFor` above) has always made the
        // page's scanner work here too, but a native pairing screen is the
        // intended answer on every platform, not a permission grant this app
        // happens to make — so the same handoff `onRescan` already uses below
        // runs from this signal as well.
        case "needsrescan":
            Diagnostics.log("page needs a rescan — returning to native pairing")
            delegate?.sessionViewControllerDidRequestRescan(self)

        case "heartbeat":
            heartbeats += 1
            lastHeartbeatAt = Date()
            // Once a second, the one question a person would ask if they
            // could see the phone: is the sound coming out of the speaker?
            // Route notifications are not a complete account of how the
            // output moves — the app shares the device with the WKWebView's
            // own audio session in another process, and a route change we
            // read as our own echo is suppressed by design — so this is the
            // net underneath them. Costs a port-type comparison when all is
            // well.
            AudioSessionController.shared.enforceSpeakerRoute(reason: "heartbeat")
            // And the prior question, which decides the answer to that one:
            // are we even the session the system is routing for? An
            // interruption with no end leaves this app holding nothing
            // while the web view's own session — the one without
            // `.defaultToSpeaker` — decides where the voice comes out.
            AudioSessionController.shared.recoverIfInactive(reason: "heartbeat")
            if pageFrozenReported {
                pageFrozenReported = false
                Diagnostics.log("page heartbeat resumed after a freeze")
            }
            if !tokenSpent, body["paired"] as? Bool == true {
                tokenSpent = true
                pairing.pendingToken = nil
                PairingStore.spendToken()
            }
            let pushed = body["pushed"] as? Int ?? 0
            let state = body["contextState"] as? String ?? "?"
            observe(framesIn: pushed,
                    contextState: state,
                    fallback: body["fallback"] as? Bool ?? false)
            // One line every fifteen seconds: enough to read the shape of a
            // commute afterwards, not enough to bury everything else.
            if heartbeats % 15 == 1 {
                let mode = body["mode"] as? String ?? "?"
                let hidden = body["hidden"] as? Bool ?? false
                Diagnostics.log("page: mic \(mode), \(pushed) frames in, context \(state), hidden \(hidden), native buffers \(mic.buffersDelivered)")
                // Beside it, once every fifteen seconds, what the audio
                // session believes — so a session read back after a commute
                // says where the sound was going as well as whether it was
                // moving.
                AudioSessionController.shared.logSnapshot("heartbeat \(heartbeats)")
            }

        default:
            break
        }
    }
}

/// `WKUserContentController` retains its message handlers, and this one is a
/// view controller that owns the web view. Without the weak hop the session
/// screen could never be deallocated.
final class WeakScriptMessageHandler: NSObject, WKScriptMessageHandler {

    private weak var target: WKScriptMessageHandler?

    init(target: WKScriptMessageHandler) {
        self.target = target
    }

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage) {
        target?.userContentController(userContentController, didReceive: message)
    }
}
