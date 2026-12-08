import Foundation

// Compiled against the macOS SDK by `Tests/run.sh`, because `Pairing.swift`
// imports nothing that is iOS-only. The one piece of branching logic in the
// app that can be executed without a phone, so it is the one piece that gets
// executed.

var failures = 0

func expect(_ name: String, _ passed: Bool) {
    print((passed ? "ok   " : "FAIL ") + name)
    if !passed { failures += 1 }
}

// What the Mac's QR actually encodes — vori/remote/controller.py:pairing_url
let scanned = PairingStore.parse("https://remote.ginu.ai/r/abc123XYZ")
expect("QR: origin is scheme + host only", scanned?.origin.absoluteString == "https://remote.ginu.ai")
expect("QR: token is the last path component", scanned?.pendingToken == "abc123XYZ")
expect("QR: the first load carries the token",
       scanned?.sessionURL.absoluteString == "https://remote.ginu.ai/r/abc123XYZ")

// The whole point of spending the token: the page treats a token in the URL
// as a fresh scan and demands the passcode again.
var spent = scanned!
spent.pendingToken = nil
expect("spent: every later load is the bare /r",
       spent.sessionURL.absoluteString == "https://remote.ginu.ai/r")

let query = PairingStore.parse("https://remote.ginu.ai/r?t=tok-9")
expect("?t= form: token", query?.pendingToken == "tok-9")
expect("?t= form: origin", query?.origin.absoluteString == "https://remote.ginu.ai")

let lan = PairingStore.parse("http://192.168.1.20:8787/r/zz")
expect("LAN http with a port survives intact",
       lan?.origin.absoluteString == "http://192.168.1.20:8787" && lan?.pendingToken == "zz")

let bare = PairingStore.parse("https://remote.ginu.ai")
expect("a bare origin parses with no token", bare != nil && bare?.pendingToken == nil)

expect("a wifi QR is refused", PairingStore.parse("WIFI:S:home;T:WPA;P:secret;;") == nil)
expect("a mailto is refused", PairingStore.parse("mailto:someone@example.com") == nil)
expect("plain text is refused", PairingStore.parse("hello there") == nil)
expect("empty is refused", PairingStore.parse("   ") == nil)
expect("whitespace around a good link is tolerated",
       PairingStore.parse("  https://remote.ginu.ai/r/t1  ")?.pendingToken == "t1")
expect("a deep path is not mistaken for a token",
       PairingStore.parse("https://example.com/a/b/c")?.pendingToken == nil)

exit(failures == 0 ? 0 : 1)
