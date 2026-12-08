/**
 * Which shell is this bundle running inside.
 *
 * One predicate, one meaning: **inside the iOS app**. It is not a viewport
 * question and must never become one — §5 draws the line explicitly, "the
 * delete-account control is hidden on **iOS** specifically, not at phone
 * width generally — a phone-shaped browser window on the Mac keeps it."
 * `useIsDesktop` is therefore the wrong tool for anything below, and the
 * phone's own `ITEMS.phone` set in `nav.tsx` is a third thing again.
 *
 * `window.__voriNative` is NativeMicScript.swift's bridge marker, installed
 * as a `WKUserScript` unconditionally on every page load inside vori-ios
 * (SessionViewController.swift), regardless of the native-mic preference, and
 * it exists in no other browser. It was already this codebase's one reliable
 * "am I inside the iOS shell" signal — `remote/rtc.ts` has used it for audio
 * routing since the earpiece work — so it is reused here rather than a UA
 * sniff. It moved out of that file when a second caller needed it; there is
 * exactly one definition and this is it.
 */
export function isNativeIOSShell(): boolean {
  return typeof window !== 'undefined' && '__voriNative' in window;
}

/**
 * Tells whichever native shell this page is running inside that it must
 * show its OWN pairing screen instead of this page's camera scanner
 * (remote-android bug: a OnePlus 7 Pro rendered a black box
 * because the Android app deliberately carries no `CAMERA` permission —
 * its native pairing screen uses the Play services code scanner, which
 * needs none — so the WebView can never grant `LandingScreen`'s
 * `getUserMedia` a real camera).
 *
 * `window.webkit.messageHandlers.voriNative.postMessage` is the one
 * channel both native hosts already answer: `NativeMicScript.swift`
 * defines it for real on iOS, and `PageBridge.kt`'s prelude defines the
 * same name on Android and forwards it to `WebViewCompat`'s listener.
 * Every message this page posts down it is a plain object with a `type`,
 * matching the vocabulary `SessionViewController.userContentController`
 * and `SessionActivity.onPageMessage` already switch on — this adds one
 * more member, `needsrescan`, rather than a second channel.
 *
 * A no-op wherever `isNativeIOSShell()` is false: a real browser has
 * nothing listening on `window.webkit`, and its own camera scanner is
 * exactly the right thing for it to show.
 */
export function notifyNativeHostRescanNeeded(): void {
  if (!isNativeIOSShell()) return;
  try {
    (window as unknown as {
      webkit?: { messageHandlers?: { voriNative?: { postMessage?: (message: unknown) => void } } };
    }).webkit?.messageHandlers?.voriNative?.postMessage?.({ type: 'needsrescan' });
  } catch {
    // Same guard NativeMicScript's own `post` uses: a bridge that isn't
    // there yet, or a host that refuses the call, must not throw into
    // the render this runs from.
  }
}
