# ginu-android

A native Kotlin shell for Ginu running on Android 10+.

## Setup

```bash
export JAVA_HOME=/opt/homebrew/opt/openjdk@17
export ANDROID_HOME=/opt/homebrew/share/android-commandlinetools
export PATH="$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:$PATH"
```

## Build

```bash
./gradlew :app:testDebugUnitTest :app:assembleDebug
```

## Run on Emulator

```bash
scripts/emu.sh "https://remote.ginu.ai/r/<token>"
```

## Architecture

- **Kotlin 2.0** with Android Views (no Compose)
- **minSdk 29**, **compileSdk/targetSdk 36**
- **AGP 8.7.3**, **Gradle 8.11.1**, **JDK 17**
- **Application ID**: `ai.ginu.android`

## Files

- `Pairing.kt`: URL parsing for `https://host/r/<token>` format
- `MainActivity.kt`: Launch decision (paired → session, else pairing)
- `HomeActivity.kt` / `HomeCarousel.kt` / `CarouselPolicy.kt`: the unpaired home — a full-bleed photo carousel (6 s, slow crossfade, swipe, dots, still when animations are removed) over a per-slide ambient colour layer (RenderEffect blur on Android 12+, pre-blurred `*_blur.webp` below), then mark, line, *Pair this phone* and *About Ginu*
- `PairingActivity.kt`: Typed URL input
- `SessionActivity.kt`: WebView with paired origin; page messages, heartbeats, page-liveness clock, token spend
- `PageBridge.kt`: document-start injection (Android prelude + `NativeMicScript` JS) and the origin-scoped message listener
- `TokenSpend.kt`: R9 — the token is forgotten after `paired` holds true for 10 s (JVM-tested)
- `Diagnostics.kt` / `GinuApp.kt`: logcat tag `ginu` + `files/ginu.log` ring; startup WebView feature line
- `SessionService.kt`: foreground service (`microphone|mediaPlayback`), the session notification
  (health title, Mute/Unmute, End), wake and Wi-Fi locks, the screen-off/user-present pair; ends the
  session on End and on swipe-away (`onTaskRemoved`)
- `SessionPolicy.kt`: the service's decisions — commands, mute toggle, title and label, service types (JVM-tested)
- `SessionHub.kt`: the in-process link from the service to the live `SessionActivity`, and the session's mute state
- `BatteryPolicy.kt`: R21 (§7.4) — the manufacturer list, the evidence rule, `StallWatch` (page-heartbeat gaps
  with the screen, Doze and pairing state during each) and `BatteryStore` (JVM-tested)
- `BatteryCard.kt`: the one-line card over the session screen; *Allow* opens Android's exemption dialog

## The page script

`app/build.gradle.kts` extracts the JavaScript from `../vori-ios/Sources/NativeMicScript.swift`
into `app/build/generated/ginuAssets/native-mic.js` before every build. It is an asset source,
never committed. The build fails, naming the Swift file, if the `return #"""`…`"""#` literal or
its single `\#(enabled ? "true" : "false")` interpolation changes shape.

## Session notification

Mute from the shade sends `__voriNative.setMuted` into the page. The Android prelude listens for the
resulting `vori-native-mute` event, disables any WebView microphone track, and logs
`page: mute event received: …` — the page's own confirmation. End stops the service, releases the
locks and finishes `SessionActivity`.

```bash
adb shell dumpsys activity services ai.ginu.android | grep isForeground   # types=0x00000082
adb shell dumpsys notification --noredact | grep -A60 pkg=ai.ginu.android
```

## Battery (R21)

No exemption prompt on install. The card asks once on a listed manufacturer's first session start, and on any phone
after evidence: a page-heartbeat gap of 10 s or more while paired, with the screen off, not exempt, and in Doze.
Every gap is logged as a `stall:` line, whether or not it counts.

```bash
adb shell dumpsys battery unplug && adb shell dumpsys deviceidle force-idle   # forced Doze (A11)
adb shell dumpsys deviceidle unforce && adb shell dumpsys battery reset
adb shell dumpsys deviceidle whitelist | grep ginu                           # exempt?
adb shell dumpsys deviceidle whitelist -ai.ginu.android                     # undo an exemption
```

`REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` is fine for a sideloaded APK. If Ginu goes to Play, "core function is
continuous voice" is the policy case to argue; nothing is built for that.

## Diagnostics

```bash
adb shell run-as ai.ginu.android cat files/ginu.log   # the copy to trust
adb logcat -s ginu                                     # drops lines under load
```
