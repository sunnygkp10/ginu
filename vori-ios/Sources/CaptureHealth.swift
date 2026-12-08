import Foundation
#if canImport(UIKit)
import UIKit
#endif

/// Whether the microphone is actually reaching the page — which is a
/// different question from the one iOS's orange dot answers.
///
/// The dot means "an audio session is recording". The dot was
/// on for the whole of two sessions in which not one frame reached the Mac:
/// `AVAudioEngine` was capturing, buffers were being handed to the web view,
/// and the page's `AudioContext` sat in `interrupted` the entire time, so the
/// Web Audio graph never ran and the `MediaStreamTrack` carried nothing. The
/// system indicator cannot see past the audio session; this can, because it
/// is fed by both ends — the native buffer count and the page's own
/// frames-in counter — and it believes neither on its own.
///
/// Deliberately Foundation-only. It is the one piece of the audio path that
/// can be compiled and tested on a machine with no iOS SDK attached
/// (`Tests/CaptureHealthTests.swift`), and the liveness rule is the part
/// most worth having tests for.
enum CaptureHealth: Equatable {

    /// The page has not asked for a microphone.
    case idle
    /// Asked for, and not yet delivering. Normal for a second or two.
    case starting
    /// Frames are reaching the page's graph.
    case live
    /// Live, and sending silence on purpose. Still healthy.
    case muted
    /// Supposed to be live and is not. This is the state that had no name.
    case stalled(Stall)
    /// Native capture gave up and the page is on WebKit's microphone, which
    /// works in the foreground and mutes when the screen goes off.
    case fallback
    /// No microphone at all — native failed and WebKit would not take over.
    case unavailable

    /// Why it stalled, because the three causes want three different repairs.
    enum Stall: Equatable {
        /// The page's `AudioContext` is not `running`. Kills playback as
        /// well as capture; the repair is to resume the context.
        case contextNotRunning(String)
        /// Native buffers are arriving and the page's counter is frozen —
        /// the page-side graph is broken. The repair is page-side.
        case pageNotConsuming
        /// The native buffer count itself is frozen. The engine is dead
        /// whatever it claims; the repair is to rebuild capture.
        case engineNotDelivering
    }

    /// What the on-screen handle says. Silence when healthy: a signal that
    /// talks when nothing is wrong is a signal nobody reads.
    var indicatorTitle: String {
        switch self {
        case .idle, .live: return "Ginu"
        case .starting: return "Ginu · starting"
        case .muted: return "Ginu · muted"
        case .stalled(.contextNotRunning): return "Ginu · audio interrupted"
        case .stalled: return "Ginu · not reaching the computer"
        case .fallback: return "Ginu · mic stops with the screen"
        case .unavailable: return "Ginu · no microphone"
        }
    }

    /// How loudly to draw it. The view layer owns the colours; this owns the
    /// judgement about which of them is deserved.
    enum Severity { case normal, warning, fault }

    var severity: Severity {
        switch self {
        case .idle, .starting, .live: return .normal
        case .muted, .fallback: return .warning
        case .stalled, .unavailable: return .fault
        }
    }

    /// The line the controls sheet shows, which has room to say more.
    var explanation: String {
        switch self {
        case .idle: return "The page has not asked for the microphone yet."
        case .starting: return "Starting capture."
        case .live: return "Reaching the computer."
        case .muted: return "Muted — sending silence, on purpose."
        case .stalled(.contextNotRunning(let state)):
            return "The page's audio is \(state), so neither the microphone nor the speaker works. Trying to resume it."
        case .stalled(.pageNotConsuming):
            return "Capture is running but the page is not taking the audio. Rebuilding."
        case .stalled(.engineNotDelivering):
            return "Capture has stopped delivering. Rebuilding."
        case .fallback:
            return "On the web view's microphone. It works now and will mute when the screen goes off."
        case .unavailable:
            return "No microphone is available. Reload the session."
        }
    }
}

#if canImport(UIKit)
extension CaptureHealth.Severity {
    /// `nil` when nothing is wrong: the handle sits on the page's near-black
    /// and the controls sheet on a system background, so they disagree about
    /// what "fine" should look like and agree about what trouble looks like.
    var alertColour: UIColor? {
        switch self {
        case .normal: return nil
        case .warning: return UIColor(red: 0.88, green: 0.66, blue: 0.28, alpha: 1)
        case .fault: return UIColor(red: 0.92, green: 0.42, blue: 0.36, alpha: 1)
        }
    }
}
#endif

/// One sample of both ends of the audio path, taken once per page heartbeat.
struct CaptureSample {
    /// The page called `getUserMedia` and has not released it.
    var wantsCapture: Bool
    /// `AVAudioEngine` believes it is capturing.
    var engineRunning: Bool
    /// Native has exhausted its retries.
    var engineGaveUp: Bool
    /// The page is on WebKit's own capture instead.
    var usingDeviceFallback: Bool
    var muted: Bool
    /// Buffers handed to the web view since launch — the native end.
    var buffersDelivered: Int
    /// Frames the page says it took in — the far end of the same pipe.
    var framesIn: Int
    /// `AudioContext.state` as the page reports it. WebKit adds
    /// `interrupted` to the three states the spec defines.
    var contextState: String
}

/// Turns a stream of samples into a verdict.
///
/// The rule is the one the brief named: a counter that does not move across
/// two consecutive ticks, while the microphone is supposed to be open, is a
/// dead path and not a quiet moment. At a 2048-frame buffer on a 48 kHz
/// input that is a buffer every 43 ms, so two one-second ticks of no
/// movement is roughly forty-six missing buffers. Muting does not trip it:
/// a muted microphone sends zeroes rather than nothing, precisely so that
/// "quiet" and "dead" stay distinguishable.
struct CaptureMonitor {

    /// Consecutive frozen ticks before a counter is called dead.
    static let frozenTicks = 2

    private var lastBuffers = -1
    private var lastFrames = -1
    private var buffersFrozen = 0
    private var framesFrozen = 0

    /// Cleared whenever capture is rebuilt, so a rebuild is not immediately
    /// judged on the counters of the thing it replaced.
    mutating func reset() {
        lastBuffers = -1
        lastFrames = -1
        buffersFrozen = 0
        framesFrozen = 0
    }

    mutating func observe(_ sample: CaptureSample) -> CaptureHealth {
        // Ahead of `wantsCapture`, because one road to the fallback is the
        // page giving up on the bridge entirely — at which point native
        // capture is genuinely not wanted and the microphone is genuinely
        // WebKit's. That is a state worth naming, not silence.
        if sample.usingDeviceFallback {
            reset()
            return .fallback
        }
        guard sample.wantsCapture else {
            reset()
            return .idle
        }

        buffersFrozen = sample.buffersDelivered == lastBuffers ? buffersFrozen + 1 : 0
        framesFrozen = sample.framesIn == lastFrames ? framesFrozen + 1 : 0
        lastBuffers = sample.buffersDelivered
        lastFrames = sample.framesIn

        if sample.engineGaveUp { return .unavailable }
        if !sample.engineRunning { return .starting }

        // Nothing has come through yet. Starting is a real state and it is
        // not a fault until the counters have had something to freeze at.
        if sample.buffersDelivered == 0 { return .starting }

        // The context first: it is upstream of both counters and it takes
        // the speaker with it, so it is the most useful thing to say.
        if sample.contextState != "running" {
            return .stalled(.contextNotRunning(sample.contextState))
        }
        if buffersFrozen >= Self.frozenTicks {
            return .stalled(.engineNotDelivering)
        }
        // Buffers are moving and the page's counter is not. Frozen at zero
        // counts: a pipe that never carried anything is as broken as one
        // that stopped.
        if framesFrozen >= Self.frozenTicks {
            return .stalled(.pageNotConsuming)
        }

        return sample.muted ? .muted : .live
    }
}
