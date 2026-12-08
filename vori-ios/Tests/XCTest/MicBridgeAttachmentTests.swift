import AVFoundation
import XCTest

/// Regression coverage for the crash: seven identical
/// `EXC_CRASH`/`SIGABRT` reports, all inside `AVAudioEngineGraph::RemoveNode`,
/// reached from `MicBridge.stopEngine(announce:)` calling `engine.detach(player)`
/// on a node the engine no longer had attached.
///
/// This has to live in an XCTest target rather than `Tests/run.sh`'s
/// Foundation-only harness: the failure is a property of the real
/// `AVAudioEngine`/`AVAudioNode` graph, and `Tests/run.sh` deliberately never
/// links AVFoundation because it predates Xcode being available on this
/// machine at all (see that file's header comment). It genuinely could not
/// have covered this before now.
///
/// Superseded as the crash fix: the guard did not stop the AirPods crash,
/// because the node was still attached when `detachNode:` raised.
/// `stopEngine` no longer detaches at all. These tests now only pin the
/// `AVAudioNode.engine` behaviour `probeReattachTone` still relies on. The
/// rebuild contract is in `MicBridgeRebuildTests`.
final class MicBridgeAttachmentTests: XCTestCase {

    /// `AVAudioNode.engine` is the fact the fix reads. Confirm it actually
    /// goes nil the moment a node leaves an engine's graph — including when
    /// something other than our own code detaches it, which is the shape of
    /// the real bug (a route change invalidating the graph out from under a
    /// Swift reference that survives untouched).
    func testEngineReferenceGoesNilOnceDetached() {
        let engine = AVAudioEngine()
        let player = AVAudioPlayerNode()

        engine.attach(player)
        XCTAssertTrue(player.engine === engine)

        engine.detach(player)
        XCTAssertNil(player.engine)
    }

    /// The guard itself: detaching only when the node is still attached to
    /// *this* engine must be safe to call twice, and safe to call on a node
    /// that something else already removed from the graph — which is
    /// exactly the sequence `stopEngine` followed by another `stopEngine`
    /// (or a route change beating it to the detach) produces.
    func testGuardedDetachIsSafeAfterExternalDetach() {
        let engine = AVAudioEngine()
        let player = AVAudioPlayerNode()
        engine.attach(player)

        // Something else — a route change collapsing the graph, in
        // production — removes the node before our own teardown runs.
        engine.detach(player)

        // `MicBridge.stopEngine`'s guard, reproduced: detach only if the
        // node is still attached to this engine.
        func guardedDetach(_ node: AVAudioNode, from engine: AVAudioEngine) {
            if node.engine === engine {
                engine.detach(node)
            }
        }

        guardedDetach(player, from: engine)
        guardedDetach(player, from: engine) // calling it twice must also be safe

        // The engine itself is still usable afterwards — the guard didn't
        // just avoid the crash, it left the graph in a working state.
        let fresh = AVAudioPlayerNode()
        engine.attach(fresh)
        engine.connect(fresh, to: engine.mainMixerNode, format: nil)
        XCTAssertTrue(fresh.engine === engine)
    }

    /// The same shape guards `probeReattachTone`'s attach/connect. A node
    /// that is attached, then loses its engine externally, must be safely
    /// re-attachable rather than skipped forever because a one-shot "have I
    /// ever attached this" flag stayed true.
    func testGuardedReattachRecoversAfterExternalDetach() {
        let engine = AVAudioEngine()
        let player = AVAudioPlayerNode()
        engine.attach(player)
        engine.detach(player)
        XCTAssertNil(player.engine)

        func guardedAttach(_ node: AVAudioNode, to engine: AVAudioEngine) {
            if node.engine !== engine {
                engine.attach(node)
            }
        }

        guardedAttach(player, to: engine)
        XCTAssertTrue(player.engine === engine)

        // Connecting after the guarded re-attach must not raise.
        let format = AVAudioFormat(standardFormatWithSampleRate: 44100, channels: 1)!
        engine.connect(player, to: engine.mainMixerNode, format: format)
    }
}
