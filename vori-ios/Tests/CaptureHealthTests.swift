// The liveness rule, compiled and run.
// `CaptureHealth.swift` is Foundation-only for exactly this reason: it is
// the one part of the audio path that can be exercised on a machine with no
// iOS SDK, and it is the part that decides whether a silently frozen
// capture gets noticed. The failure it exists to catch — engine running,
// buffers flowing, page frozen, orange dot lit, nothing reaching the Mac —
// is the second case below, and it is the one that ran unnoticed for two
// whole sessions.
//
// Compiled by Tests/run.sh as main.swift alongside Sources/CaptureHealth.swift.

import Foundation

var failures = 0

func check(_ name: String, _ passed: Bool) {
    print((passed ? "ok   " : "FAIL ") + name)
    if !passed { failures += 1 }
}

func sample(wants: Bool = true,
            running: Bool = true,
            gaveUp: Bool = false,
            fallback: Bool = false,
            muted: Bool = false,
            buffers: Int,
            frames: Int,
            context: String = "running") -> CaptureSample {
    CaptureSample(wantsCapture: wants,
                  engineRunning: running,
                  engineGaveUp: gaveUp,
                  usingDeviceFallback: fallback,
                  muted: muted,
                  buffersDelivered: buffers,
                  framesIn: frames,
                  contextState: context)
}

// ── healthy ──────────────────────────────────────────────────────────
do {
    var monitor = CaptureMonitor()
    _ = monitor.observe(sample(buffers: 20, frames: 40_000))
    _ = monitor.observe(sample(buffers: 43, frames: 88_000))
    let verdict = monitor.observe(sample(buffers: 66, frames: 136_000))
    check("both counters climbing reads as live", verdict == .live)
}

// ── the failure ───────────────────────────────────────────
do {
    var monitor = CaptureMonitor()
    _ = monitor.observe(sample(buffers: 25, frames: 120_000))
    _ = monitor.observe(sample(buffers: 48, frames: 120_000))
    let verdict = monitor.observe(sample(buffers: 71, frames: 120_000))
    check("native delivering into a frozen page is a stall, not health",
          verdict == .stalled(.pageNotConsuming))
}

do {
    var monitor = CaptureMonitor()
    _ = monitor.observe(sample(buffers: 25, frames: 120_000, context: "interrupted"))
    let verdict = monitor.observe(sample(buffers: 48, frames: 120_000, context: "interrupted"))
    check("an interrupted context is named before the counters are blamed",
          verdict == .stalled(.contextNotRunning("interrupted")))
    check("and it is a fault, not a warning", verdict.severity == .fault)
    check("and the indicator says so rather than saying 'mic on'",
          verdict.indicatorTitle == "Ginu · audio interrupted")
}

do {
    var monitor = CaptureMonitor()
    _ = monitor.observe(sample(buffers: 25, frames: 120_000))
    _ = monitor.observe(sample(buffers: 25, frames: 120_000))
    let verdict = monitor.observe(sample(buffers: 25, frames: 120_000))
    check("a frozen native counter blames the engine, not the page",
          verdict == .stalled(.engineNotDelivering))
}

// ── the states that are not faults ───────────────────────────────────
do {
    var monitor = CaptureMonitor()
    check("nothing asked for the microphone",
          monitor.observe(sample(wants: false, buffers: 0, frames: 0)) == .idle)
}

do {
    var monitor = CaptureMonitor()
    check("asked for and not yet delivering is starting, not broken",
          monitor.observe(sample(buffers: 0, frames: 0)) == .starting)
    check("and so is an engine that has not come up yet",
          monitor.observe(sample(running: false, buffers: 0, frames: 0)) == .starting)
}

do {
    var monitor = CaptureMonitor()
    // Muting sends zeroes rather than nothing, so both counters keep
    // climbing. That is the whole point of sending silence.
    _ = monitor.observe(sample(muted: true, buffers: 20, frames: 40_000))
    _ = monitor.observe(sample(muted: true, buffers: 43, frames: 88_000))
    let verdict = monitor.observe(sample(muted: true, buffers: 66, frames: 136_000))
    check("muted is healthy, and does not read as a dead path", verdict == .muted)
    check("muted warns rather than faults", verdict.severity == .warning)
}

do {
    var monitor = CaptureMonitor()
    _ = monitor.observe(sample(muted: true, buffers: 20, frames: 40_000))
    _ = monitor.observe(sample(muted: true, buffers: 20, frames: 40_000))
    let verdict = monitor.observe(sample(muted: true, buffers: 20, frames: 40_000))
    check("but a muted microphone that stopped sending silence is still dead",
          verdict == .stalled(.engineNotDelivering))
}

do {
    var monitor = CaptureMonitor()
    let verdict = monitor.observe(sample(fallback: true, buffers: 25, frames: 120_000))
    check("the WebKit fallback is its own state", verdict == .fallback)
    check("and it warns, because it dies with the screen",
          verdict.severity == .warning)
}

do {
    var monitor = CaptureMonitor()
    let verdict = monitor.observe(sample(running: false, gaveUp: true, buffers: 0, frames: 0))
    check("giving up is distinguishable from starting", verdict == .unavailable)
    check("and it is a fault", verdict.severity == .fault)
}

// ── a rebuild is not judged on the old engine's counters ─────────────
do {
    var monitor = CaptureMonitor()
    _ = monitor.observe(sample(buffers: 25, frames: 120_000))
    _ = monitor.observe(sample(buffers: 25, frames: 120_000))
    check("frozen", monitor.observe(sample(buffers: 25, frames: 120_000)) == .stalled(.engineNotDelivering))
    monitor.reset()
    let verdict = monitor.observe(sample(buffers: 26, frames: 120_400))
    check("after a rebuild the counters start again rather than re-condemning",
          verdict == .live)
}

// ── recovery is immediate; there is no hysteresis on the way back ────
do {
    var monitor = CaptureMonitor()
    _ = monitor.observe(sample(buffers: 25, frames: 120_000, context: "interrupted"))
    _ = monitor.observe(sample(buffers: 48, frames: 120_000, context: "interrupted"))
    let verdict = monitor.observe(sample(buffers: 71, frames: 124_000, context: "running"))
    check("a resumed context reads as live on the very next tick", verdict == .live)
}

print(failures == 0 ? "capture health: all checks passed" : "capture health: \(failures) failed")
exit(failures == 0 ? 0 : 1)
