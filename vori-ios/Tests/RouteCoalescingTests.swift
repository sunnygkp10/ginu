// The route-change coalescing window, compiled and run.
//
// `RouteCoalescing.swift` is Foundation-only for the same reason
// `CaptureHealth.swift` is: it is the one part of the route-change rebuild
// path that can be exercised on a machine with no iOS SDK, and the `max()`
// that makes a burst containing a device change wait the long window out —
// even when a cheaper reason re-arms the timer last — is the one line in
// `AudioSessionController.scheduleRebuild` most worth having a test for.
//
// Compiled by Tests/run.sh as main.swift alongside Sources/RouteCoalescing.swift.

import Foundation

var failures = 0

func check(_ name: String, _ passed: Bool) {
    print((passed ? "ok   " : "FAIL ") + name)
    if !passed { failures += 1 }
}

let short: TimeInterval = 0.4
let long: TimeInterval = 1.5

// ── a single reason ──────────────────────────────────────────────────
do {
    var window = RebuildWindow()
    let scheduled = window.add(isDeviceChange: true, short: short, long: long)
    check("a device-change reason schedules at the long window", scheduled == long)
}

do {
    var window = RebuildWindow()
    let scheduled = window.add(isDeviceChange: false, short: short, long: long)
    check("a non-device reason schedules at the short window", scheduled == short)
}

// ── the max() behaviour ──────────────────────────────────────────────
do {
    var window = RebuildWindow()
    _ = window.add(isDeviceChange: true, short: short, long: long)
    let scheduled = window.add(isDeviceChange: false, short: short, long: long)
    check("a device change followed by a cheap reason still fires at the long window",
          scheduled == long)
}

do {
    var window = RebuildWindow()
    _ = window.add(isDeviceChange: false, short: short, long: long)
    let scheduled = window.add(isDeviceChange: true, short: short, long: long)
    check("a cheap reason followed by a device change fires at the long window",
          scheduled == long)
}

// ── the reset ─────────────────────────────────────────────────────────
do {
    var window = RebuildWindow()
    _ = window.add(isDeviceChange: true, short: short, long: long)
    window.reset()
    let scheduled = window.add(isDeviceChange: false, short: short, long: long)
    check("after a reset, a later cheap-only burst is not stuck at the long window",
          scheduled == short)
}

print(failures == 0 ? "route coalescing: all checks passed" : "route coalescing: \(failures) failed")
exit(failures == 0 ? 0 : 1)
