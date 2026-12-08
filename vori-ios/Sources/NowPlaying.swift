import Foundation
import MediaPlayer

/// The lock screen.
///
/// iOS draws *something* there for any app holding an active audio session,
/// so the choice is between designing it and letting an empty one read as
/// broken. This is deliberately the smallest possible entry: the name, a
/// line of state, and one control.
///
/// That control is mute, and it is wired to play/pause because those are the
/// only buttons the lock screen actually renders — there is no mute command
/// in `MPRemoteCommandCenter`. Playing means vori is listening, paused means
/// the microphone is closed. Every other command is explicitly disabled so
/// no skip or scrub arrows appear beside it.
///
/// Not CallKit: it would win the audio-priority argument and lose the App
/// Store one.
final class NowPlaying {

    static let shared = NowPlaying()

    /// Called with the NEW muted state when the lock-screen button is used.
    var onMuteChanged: ((Bool) -> Void)?

    private(set) var isMuted = false
    private var wired = false

    private init() {}

    func begin() {
        wireCommands()
        publish()
    }

    func end() {
        let center = MPRemoteCommandCenter.shared()
        center.playCommand.isEnabled = false
        center.pauseCommand.isEnabled = false
        center.togglePlayPauseCommand.isEnabled = false
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
        MPNowPlayingInfoCenter.default().playbackState = .stopped
    }

    /// Set from anywhere in the app; the lock screen follows.
    func setMuted(_ muted: Bool) {
        guard muted != isMuted else { return }
        isMuted = muted
        Diagnostics.log(muted ? "microphone muted" : "microphone unmuted")
        publish()
        onMuteChanged?(muted)
    }

    /// Re-assert the entry. Worth doing on every background transition:
    /// WebKit publishes now-playing info of its own for media the page
    /// plays, and the last writer wins.
    func publish() {
        var info: [String: Any] = [:]
        info[MPMediaItemPropertyTitle] = isMuted ? "Microphone muted" : "Listening"
        info[MPMediaItemPropertyArtist] = "Ginu"
        // A live conversation has no duration and no position. Saying so
        // explicitly stops the lock screen drawing a scrubber at 0:00.
        info[MPNowPlayingInfoPropertyIsLiveStream] = true
        info[MPNowPlayingInfoPropertyPlaybackRate] = isMuted ? 0.0 : 1.0
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
        MPNowPlayingInfoCenter.default().playbackState = isMuted ? .paused : .playing
    }

    private func wireCommands() {
        guard !wired else { return }
        wired = true
        let center = MPRemoteCommandCenter.shared()

        center.playCommand.isEnabled = true
        _ = center.playCommand.addTarget { [weak self] _ in
            self?.setMuted(false)
            return .success
        }
        center.pauseCommand.isEnabled = true
        _ = center.pauseCommand.addTarget { [weak self] _ in
            self?.setMuted(true)
            return .success
        }
        center.togglePlayPauseCommand.isEnabled = true
        _ = center.togglePlayPauseCommand.addTarget { [weak self] _ in
            guard let self = self else { return .commandFailed }
            self.setMuted(!self.isMuted)
            return .success
        }

        let silenced: [MPRemoteCommand] = [
            center.nextTrackCommand,
            center.previousTrackCommand,
            center.seekForwardCommand,
            center.seekBackwardCommand,
            center.skipForwardCommand,
            center.skipBackwardCommand,
            center.changePlaybackPositionCommand,
            center.stopCommand,
        ]
        for command in silenced {
            command.isEnabled = false
        }
    }
}
