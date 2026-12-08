import Foundation

/// The pure part of route-change coalescing: which window a burst of route
/// changes should wait out before one rebuild is asked for.
///
/// Everything else in `AudioSessionController.scheduleRebuild` — the
/// `DispatchWorkItem`, the timer — needs a live run loop and an
/// `AVAudioSession` to exercise honestly. This does not, which is why it is
/// its own Foundation-only file: it is the one piece of that decision that
/// can be compiled and tested without the iOS SDK
/// (`Tests/RouteCoalescingTests.swift`).
struct RebuildWindow {

    private(set) var pending: TimeInterval = 0

    /// Folds one more reason into the current burst and returns the window
    /// the burst should now wait for.
    ///
    /// That is the longest window any reason in the burst has asked for so
    /// far, even if a cheaper reason is the one that just re-armed the
    /// timer — a device appearing or disappearing takes time to finish
    /// moving, and a burst that contains one waits it out regardless of
    /// what arrives after it.
    mutating func add(isDeviceChange: Bool, short: TimeInterval, long: TimeInterval) -> TimeInterval {
        let reasonWindow = isDeviceChange ? long : short
        pending = max(pending, reasonWindow)
        return pending
    }

    /// Called once the burst's rebuild has actually run, so the next burst
    /// starts from zero rather than inheriting this one's window.
    mutating func reset() {
        pending = 0
    }
}
