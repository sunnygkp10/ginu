import Foundation
import os.log

/// An in-memory log the controls sheet can show, because the one thing this
/// app must be able to answer after a commute is "where did it stop" — and a
/// phone in a pocket has no console attached. Deliberately not a file: the
/// interesting window is one session long, and a file is one more thing to
/// get wrong on a morning where nothing may be broken.
///
/// ## Why this is `os_log` and not `NSLog`
///
/// It was `NSLog("[vori] %@", message)`, and that cost a whole
/// evening of diagnosis: two full runs of an instrumented build produced
/// **zero** lines containing `[vori]` over `idevicesyslog`, while the same PID
/// produced tens of thousands of lines from WebKit and CoreFoundation. The
/// app was logging; the log was unreadable.
///
/// The actual lines on the cable were:
///
///     vori(Foundation)[22917] <Notice>: <private>
///
/// `NSLog` on iOS forwards to the unified log, and `%@` in a unified-log
/// format string is **private by default** — the message is collected but
/// redacted for anyone reading from outside the device. Not dropped, not
/// filtered: replaced with the word `<private>`, which is why grepping for our
/// own tag found nothing at all.
///
/// `%{public}@` is the fix, and an explicit subsystem is the improvement that
/// comes free with it: the line now announces itself as `vori(ai.ginu.ios)`
/// rather than hiding among Foundation's, so it can be selected without a
/// text match. Nothing here is sensitive — it is route descriptions and engine
/// state — so public is correct as well as convenient.
enum Diagnostics {

    private static let queue = DispatchQueue(label: "ai.ginu.ios.diagnostics")
    private static var lines: [String] = []
    private static let limit = 400

    /// Subsystem and category so the cable can filter on something better
    /// than a substring:
    ///
    ///     idevicesyslog -u <udid> -m '[vori]'
    ///     log stream --predicate 'subsystem == "ai.ginu.ios"'   # on-device
    private static let osLog = OSLog(subsystem: "ai.ginu.ios", category: "diag")

    private static let stamp: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss"
        return f
    }()

    static func log(_ message: String) {
        let line = stamp.string(from: Date()) + "  " + message
        os_log("[Ginu] %{public}@", log: osLog, type: .default, message)
        queue.sync {
            lines.append(line)
            if lines.count > limit {
                lines.removeFirst(lines.count - limit)
            }
        }
    }

    /// Newest last, which is how it reads in a scroll view pinned to the
    /// bottom.
    static func dump() -> String {
        queue.sync { lines.joined(separator: "\n") }
    }

    static func clear() {
        queue.sync { lines.removeAll() }
    }
}
