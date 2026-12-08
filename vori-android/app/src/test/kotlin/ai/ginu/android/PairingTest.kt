package ai.ginu.android

import org.junit.Assert.*
import org.junit.Test

/**
 * R3. The typed field and the QR scanner both hand their raw string to
 * [PairingParser.parse], so every case here is also a scanned-code case. The
 * iOS cases (vori-ios/Tests/PairingTests.swift) come first.
 */
class PairingTest {
    private fun refused(raw: String) = assertNull("should refuse: $raw", PairingParser.parse(raw))

    // What the Mac's QR actually encodes — vori/remote/controller.py:pairing_url
    @Test
    fun theMacsQrPairs() {
        val result = PairingParser.parse("https://remote.ginu.ai/r/abc123XYZ")
        assertEquals(Pairing("https://remote.ginu.ai", "abc123XYZ"), result)
        assertEquals("https://remote.ginu.ai/r/abc123XYZ", result?.sessionUrl)
    }

    @Test
    fun aRealTokenUrlsafeTokenPairs() {
        // secrets.token_urlsafe(24): 32 characters from [A-Za-z0-9_-].
        val token = "Zx_9-kQ2mN8pL4vR7tY1wE3uI6oA0sDf"
        assertEquals(token, PairingParser.parse("https://remote.ginu.ai/r/$token")?.token)
    }

    @Test
    fun theQueryForm() {
        assertEquals(Pairing("https://remote.ginu.ai", "tok-9"), PairingParser.parse("https://remote.ginu.ai/r?t=tok-9"))
    }

    @Test
    fun lanHttpWithAPortSurvivesIntact() {
        assertEquals(Pairing("http://192.168.1.20:8787", "zz"), PairingParser.parse("http://192.168.1.20:8787/r/zz"))
    }

    @Test
    fun aBareOriginParsesWithNoToken() {
        assertEquals(Pairing("https://remote.ginu.ai", null), PairingParser.parse("https://remote.ginu.ai"))
        assertEquals(Pairing("https://remote.ginu.ai", null), PairingParser.parse("https://remote.ginu.ai/"))
    }

    @Test
    fun theSpentFormParsesWithNoToken() {
        // What sessionUrl opens once the token is spent; pasting it back is not a guess.
        assertEquals(Pairing("https://remote.ginu.ai", null), PairingParser.parse("https://remote.ginu.ai/r"))
        assertEquals(Pairing("https://remote.ginu.ai", null), PairingParser.parse("https://remote.ginu.ai/r/"))
    }

    @Test
    fun whitespaceAroundAGoodLinkIsTolerated() {
        // Scanners and clipboards both hand back trailing newlines.
        assertEquals("t1", PairingParser.parse("  https://remote.ginu.ai/r/t1 \n")?.token)
    }

    @Test
    fun schemeAndHostCaseDoNotMatter() {
        assertEquals(Pairing("https://remote.ginu.ai", "t1"), PairingParser.parse("HTTPS://Remote.Ginu.Ai/r/t1"))
    }

    // Refusals: things a phone camera will really be pointed at.

    @Test
    fun foreignQrPayloadsAreRefused() {
        refused("WIFI:S:home;T:WPA;P:secret;;")
        refused("mailto:someone@example.com")
        refused("tel:+441234567890")
        refused("BEGIN:VCARD\nVERSION:3.0\nFN:Someone\nEND:VCARD")
        refused("otpauth://totp/Example:me?secret=JBSWY3DPEHPK3PXP")
        refused("geo:51.5,-0.12")
        refused("hello there")
        refused("4006381333931") // an EAN barcode's digits
    }

    @Test
    fun emptyIsRefused() {
        refused("")
        refused("   ")
    }

    @Test
    fun otherSchemesAreRefused() {
        refused("ftp://remote.ginu.ai/r/token")
        refused("javascript:alert(1)")
        refused("file:///sdcard/r/token")
        refused("intent://remote.ginu.ai/r/token#Intent;scheme=https;end")
    }

    @Test
    fun otherHttpsLinksAreRefusedNotTakenAsAnOrigin() {
        // A menu or a poster QR must not become the page the app loads.
        refused("https://example.com/menu")
        refused("https://example.com/a/b/c")
        refused("https://remote.ginu.ai/wrong/token")
        refused("https://remote.ginu.ai/r/token/extra")
        refused("https://example.com/?utm_source=poster")
    }

    @Test
    fun malformedPairingLinksAreRefused() {
        refused("https://")
        refused("https:///r/token")
        refused("remote.ginu.ai/r/token") // no scheme
        refused("https://remote.ginu.ai/r?t=")
        refused("https://remote.ginu.ai/r?x=token")
        refused("https://remote.ginu.ai/r?t=token&t=other")
        refused("https://remote.ginu.ai/r/tok?t=other")
        refused("https://remote.ginu.ai/r/tok#frag")
        refused("https://remote.ginu.ai/r/to%2Fken")
        refused("https://remote.ginu.ai/r/tok en")
    }

    @Test
    fun credentialsInTheLinkAreRefused() {
        refused("https://evil@remote.ginu.ai/r/token")
        refused("https://user:pass@remote.ginu.ai/r/token")
    }

    @Test
    fun sessionUrlCarriesAPendingToken() {
        assertEquals("https://remote.ginu.ai/r/abc", Pairing("https://remote.ginu.ai", "abc").sessionUrl)
    }

    @Test
    fun sessionUrlAfterTheTokenIsSpentIsBareR() {
        assertEquals("https://remote.ginu.ai/r", Pairing("https://remote.ginu.ai", null).sessionUrl)
    }
}
