# vori-ios

The iPhone app for Ginu's phone remote. It is a native shell around the same
web page the browser remote uses, so a phone can hold a conversation with a
running Ginu session, including with the screen off.

## Why it is native

Mobile Safari and `WKWebView` stop microphone capture when the screen locks
or the app goes to the background, even with the `audio` background mode
declared. So this app captures the microphone natively with `AVAudioEngine`
and hands the audio to the page (`MicBridge.swift` and
`NativeMicScript.swift`). Playback stays in the page. The app also pins the
web view so the page does not scroll, shift or zoom.

The page talks to the computer the usual way: HTTPS signalling, then Opus
over WebRTC to `aiortc` in the engine (`vori/remote/rtc.py`), with a data
channel for state.

## Pairing

The computer shows a QR code for `https://remote.ginu.ai/r/<token>`
(`vori/remote/controller.py`, `pairing_url`). The app scans it natively,
with a typed fallback. The first launch after a scan opens `/r/<token>` and
the page asks for the passcode. After the page has stored its own
credential, the app opens `/r` and rejoins without one.

The origin is kept in the keychain (`kSecAttrAccessibleAfterFirstUnlock`, so
a relaunch while the phone is locked still works). The app's one preference,
the native microphone switch, is in `UserDefaults`.

## The status handle

The label at the bottom of the session screen comes from
`CaptureHealth.swift`. It reads `Ginu` while audio is moving, and otherwise
`Ginu · starting`, `Ginu · muted`, `Ginu · audio interrupted`,
`Ginu · not reaching the computer`, `Ginu · mic stops with the screen` or
`Ginu · no microphone`. Tapping it opens the controls sheet, which shows
the in-app log.

## Files

| File | What it holds |
|---|---|
| `project.yml` | The XcodeGen spec. Project and scheme `Ginu`, bundle id `ai.ginu.ios`, iOS 16.4 and later |
| `Info.plist` | `UIBackgroundModes: [audio]`, the camera and microphone usage strings, portrait only |
| `Sources/AppDelegate.swift`, `Sources/SceneDelegate.swift` | One window, built in code, no storyboard |
| `Sources/RootViewController.swift` | Paired or not: the session screen or the home screen |
| `Sources/HomeViewController.swift`, `Sources/CarouselView.swift` | The unpaired home screen and its photo carousel |
| `Sources/PairingViewController.swift`, `Sources/Pairing.swift` | The QR scanner, URL parsing and the keychain |
| `Sources/SessionViewController.swift`, `Sources/PageLoaderView.swift` | The pinned web view and its loading screen |
| `Sources/AudioSession.swift`, `Sources/RouteCoalescing.swift` | The `.playAndRecord` audio session, interruptions, and debouncing bursts of route changes |
| `Sources/CaptureHealth.swift` | Whether audio is really reaching the page |
| `Sources/MicBridge.swift`, `Sources/NativeMicScript.swift` | Native capture and the page half of the bridge |
| `Sources/NowPlaying.swift` | The lock-screen entry and its control |
| `Sources/ControlsViewController.swift` | Mute, microphone source, reload, rescan and the log |
| `Sources/AboutViewController.swift` | The project's site, inside the app |
| `Sources/Diagnostics.swift` | The in-app log, also written to the unified log |
| `Sources/Glass.swift`, `Sources/Preferences.swift` | Native chrome styling and the one setting |
| `Sources/RouteProbe.swift` | The audio route probe, below |
| `Tests/` | Checks that run without Xcode (`run.sh`) and XCTest targets |

## Checks

```sh
bash vori-ios/Tests/run.sh
```

It parses every Swift file, compiles and runs the pairing, capture-health and
route-coalescing tests against the macOS SDK, and runs the injected
JavaScript against fakes with Node. It cannot type-check code that imports
UIKit, WebKit, AVFoundation or MediaPlayer. For that you need Xcode and
[XcodeGen](https://github.com/yonaskolb/XcodeGen):

```sh
cd vori-ios && xcodegen generate
xcodebuild -project Ginu.xcodeproj -scheme Ginu \
  -destination 'generic/platform=iOS' CODE_SIGNING_ALLOWED=NO build
```

## The route probe

Launched with `--route-probe`, the app runs the audio stages of a remote
session (media playback, `getUserMedia`, a loopback peer connection, an
inbound track) and logs the `AVAudioSession` category, mode, options and
route at each one. Tapping the icon never runs it. Optional flags:
`--probe-webkit-mic`, `--probe-acoustic`, `--probe-no-recovery` and
`--probe-modes` (about five minutes; it walks every candidate mode and
option set and measures loudness and echo suppression).

```sh
xcrun devicectl device process launch --device <udid> --console \
  --terminate-existing ai.ginu.ios --route-probe
log stream --predicate 'subsystem == "ai.ginu.ios"'
```

The same transcript is written to the app container as
`Documents/matrix.txt`:

```sh
xcrun devicectl device copy from --device <udid> --domain-type appDataContainer \
  --domain-identifier ai.ginu.ios --source Documents/matrix.txt --destination /tmp/matrix.txt
```

## Not this

- Not the Tauri iOS target in `vori-desktop/src-tauri/gen/apple`, which has
  a different bundle id (`ai.ginu.app`).
- Not CallKit, which interrupts a web view's audio session rather than
  protecting it.
- Not SwiftUI, and no storyboards.
