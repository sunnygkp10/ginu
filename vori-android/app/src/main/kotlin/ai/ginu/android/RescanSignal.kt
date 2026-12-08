package ai.ginu.android

/**
 * The page's way of saying "show your own pairing screen, not mine"
 * (remote-android bug): `vori-web`'s `PairGate` posts this the
 * instant it would otherwise mount its camera-dependent landing screen,
 * because this app carries no `CAMERA` permission — the native pairing
 * screen uses the Play services code scanner instead (R4), and the
 * WebView can never grant the page's `getUserMedia` a real one.
 *
 * One message type, matched here so `SessionActivity.onPageMessage`'s
 * dispatch is a plain call and the match itself — the one place a typo
 * against `vori-web/src/app/platform.ts`'s `notifyNativeHostRescanNeeded`
 * would silently break this — is testable off a device.
 */
object RescanSignal {
    const val MESSAGE_TYPE = "needsrescan"

    fun isRescanMessage(type: String?): Boolean = type == MESSAGE_TYPE
}
