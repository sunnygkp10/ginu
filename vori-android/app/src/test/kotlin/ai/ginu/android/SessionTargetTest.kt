package ai.ginu.android

import org.junit.Assert.*
import org.junit.Test

/**
 * `SessionActivity` is open to every app on the phone, and the page it loads
 * gets the microphone. So it loads the pairing server the phone is paired to,
 * or Ginu's own, and nothing else.
 */
class SessionTargetTest {
    private val ginu = Pairing("https://remote.ginu.ai", null)
    private val lan = Pairing("http://192.168.1.20:8787", "tok")

    private fun url(raw: String?, stored: Pairing?) = SessionTarget.of(raw, stored)?.sessionUrl

    @Test
    fun anAddressThatIsNotThePairedOneIsRefused() {
        for (stored in listOf(null, ginu, lan)) {
            for (raw in listOf(
                "https://evil.example/r", "https://evil.example/r/tok", "https://evil.example",
                "https://remote.ginu.ai.evil.example/r", "https://remote.ginu.ai@evil.example/r",
                "https://evil.example/remote.ginu.ai", "http://remote.ginu.ai/r", "https://remote.ginu.ai:8443/r",
                "https://remote.ginu.ai\\@evil.example/r", "http://192.168.1.20:8787.evil.example/r",
                "http://192.168.1.20:87871/r", "http://192.168.1.20/r", "https://192.168.1.20:8787/r",
                "javascript:alert(1)", "file:///sdcard/x.html", "content://x/y", "data:text/html,x", "", "r",
            )) {
                assertNull("should refuse $raw (paired to ${stored?.origin})", url(raw, stored))
            }
        }
    }

    @Test
    fun thePairedAddressOpens() {
        assertEquals("http://192.168.1.20:8787/r/tok", url(lan.sessionUrl, lan))
        assertEquals("https://remote.ginu.ai/r", url(ginu.sessionUrl, ginu))
    }

    @Test
    fun aGinuLinkOpensWhetherOrNotThePhoneIsPaired() {
        for (stored in listOf(null, ginu, lan)) {
            assertEquals("https://remote.ginu.ai/r/abc", url("https://remote.ginu.ai/r/abc", stored))
            assertEquals("https://remote.ginu.ai/r/abc", url("https://remote.ginu.ai/r?t=abc", stored))
            assertEquals("https://remote.ginu.ai/r", url(null, stored))
        }
    }

    @Test
    fun onlyTheSessionsOwnOriginIsItsOwn() {
        for (u in listOf("https://remote.ginu.ai", "https://remote.ginu.ai/", "https://remote.ginu.ai/r?x#y",
                         "HTTPS://Remote.Ginu.Ai/r", "https://remote.ginu.ai?x")) {
            assertTrue(u, SessionTarget.sameOrigin(u, ginu.origin))
        }
        for (u in listOf("https://remote.ginu.ai.evil.example/", "https://remote.ginu.ai@evil.example/",
                         "https://remote.ginu.ai:8443/", "http://remote.ginu.ai/", "https://remote.ginu.aix",
                         "intent://remote.ginu.ai", "null", "")) {
            assertFalse(u, SessionTarget.sameOrigin(u, ginu.origin))
        }
        assertTrue(SessionTarget.sameOrigin("http://192.168.1.20:8787/r", lan.origin))
        assertFalse(SessionTarget.sameOrigin("http://192.168.1.20:87871/r", lan.origin))
    }
}
