import AVFoundation
import XCTest
@testable import Ginu

/// Regression coverage for the AirPods crash (→): a
/// Bluetooth route change, then `requestRestart` → `stopEngine` →
/// `engine.detach(silentPlayer)` on a graph AVAudioEngine had just
/// reconfigured, which raised an NSException Swift cannot catch.
///
/// The real trigger — HFP renegotiating the hardware rate — only exists on a
/// phone. What these pin down is the contract the crash depended on: the
/// rebuild stops the engine and never detaches, and a raise anywhere in the
/// graph code becomes a failed attempt rather than an abort.
final class MicBridgeRebuildTests: XCTestCase {

    /// An engine that writes down what was done to it, and can be told to
    /// raise the way AVAudioEngine does on a stale graph.
    final class RecordingEngine: AVAudioEngine {
        var calls: [String] = []
        var raiseOn: Set<String> = []

        private func record(_ call: String) {
            calls.append(call)
            if raiseOn.contains(call) {
                NSException(name: .internalInconsistencyException,
                            reason: "required condition is false: test raise in \(call)",
                            userInfo: nil).raise()
            }
        }

        override func stop() { record("stop"); super.stop() }
        override func detach(_ node: AVAudioNode) { record("detach"); super.detach(node) }
        override func attach(_ node: AVAudioNode) { record("attach"); super.attach(node) }
        override var inputNode: AVAudioInputNode { record("inputNode"); return super.inputNode }
    }

    private var made: [RecordingEngine] = []

    private func makeBridge(raiseOn: Set<String> = []) -> MicBridge {
        made = []
        var first = true
        return MicBridge(makeEngine: { [unowned self] in
            let engine = RecordingEngine()
            // Only the first engine misbehaves; its replacement is healthy,
            // which is what lets the retry succeed on a real phone.
            if first { engine.raiseOn = raiseOn; first = false }
            self.made.append(engine)
            return engine
        })
    }

    /// The crash path, minus the hardware: a live voice-processed capture
    /// with its silent player in the graph, torn down for a rebuild. The old
    /// code detached the player first, then stopped. Now it stops and never
    /// detaches; the player goes down with the discarded engine.
    func testRebuildStopsTheEngineAndNeverDetaches() {
        let bridge = makeBridge()
        let old = made[0]
        let player = AVAudioPlayerNode()
        old.attach(player)
        old.connect(player, to: old.mainMixerNode, format: nil)
        old.calls = []
        bridge.testAdoptLiveCapture(silentPlayer: player)

        bridge.stopEngine(announce: false)

        XCTAssertTrue(old.calls.contains("stop"), "the old engine must be stopped: \(old.calls)")
        XCTAssertFalse(old.calls.contains("detach"), "no detach on a graph a route change may have invalidated: \(old.calls)")
        if let stop = old.calls.firstIndex(of: "stop"), let detach = old.calls.firstIndex(of: "detach") {
            XCTAssertLessThan(stop, detach, "stop must precede any detach")
        }
        XCTAssertFalse(bridge.engine === old, "the rebuild must build on a fresh engine")
        XCTAssertTrue(player.engine === old, "the player stays with the engine it belonged to")
        XCTAssertFalse(bridge.isRunning)
    }

    /// A raise during teardown is logged and the engine discarded anyway.
    func testTeardownRaiseIsCaughtAndTheEngineStillReplaced() {
        let bridge = makeBridge(raiseOn: ["stop"])
        let old = made[0]
        bridge.testAdoptLiveCapture(silentPlayer: nil)

        bridge.stopEngine(announce: false)

        XCTAssertEqual(old.calls, ["stop"])
        XCTAssertFalse(bridge.engine === old)
        XCTAssertFalse(bridge.isRunning)
    }

    /// A raise while building the graph is a failed attempt — `false`, so
    /// the retry ladder takes over — with a fresh engine for the next try.
    func testGraphRaiseDuringStartIsAFailedAttemptNotAnAbort() {
        let bridge = makeBridge(raiseOn: ["inputNode"])
        let old = made[0]

        XCTAssertFalse(bridge.startEngine(voiceProcessing: false))

        XCTAssertEqual(old.calls.first, "inputNode")
        XCTAssertFalse(bridge.engine === old, "a raised engine is not built on again")
        XCTAssertFalse(bridge.isRunning)
    }

    /// The shim itself: the exception comes back as an error that carries
    /// the reason string every crash report so far has been missing.
    func testCatcherTurnsARaiseIntoAnErrorWithItsReason() {
        XCTAssertThrowsError(try ObjCExceptionCatcher.run {
            NSException(name: .invalidArgumentException, reason: "node not attached", userInfo: nil).raise()
        }) { error in
            XCTAssertTrue(error.localizedDescription.contains("node not attached"), error.localizedDescription)
        }
        XCTAssertNoThrow(try ObjCExceptionCatcher.run {})
    }

    /// A configuration change that stopped a running capture asks for one
    /// rebuild through the same coalesced path a route change uses; a second
    /// notice before it runs does not stack another, and a notice about
    /// some other engine is ignored.
    func testConfigurationChangeRequestsOneCoalescedRebuild() {
        let bridge = makeBridge()
        bridge.testAdoptLiveCapture(silentPlayer: nil)
        defer { bridge.release() }

        NotificationCenter.default.post(name: .AVAudioEngineConfigurationChange, object: AVAudioEngine())
        XCTAssertFalse(bridge.rebuildPending, "another engine's change is not ours")

        NotificationCenter.default.post(name: .AVAudioEngineConfigurationChange, object: bridge.engine)
        XCTAssertTrue(bridge.rebuildPending)
        NotificationCenter.default.post(name: .AVAudioEngineConfigurationChange, object: bridge.engine)
        XCTAssertTrue(bridge.rebuildPending)
    }

    /// Without a capture the page wants, a configuration change is nothing
    /// to repair.
    func testConfigurationChangeIgnoredWhenCaptureIsNotWanted() {
        let bridge = makeBridge()
        NotificationCenter.default.post(name: .AVAudioEngineConfigurationChange, object: bridge.engine)
        XCTAssertFalse(bridge.rebuildPending)
    }
}
