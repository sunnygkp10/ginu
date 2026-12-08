package ai.ginu.android

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RescanSignalTest {

    @Test
    fun matchesTheExactMessageTypeVoriWebPosts() {
        // Must stay byte-for-byte equal to `notifyNativeHostRescanNeeded`'s
        // `{ type: 'needsrescan' }` in vori-web/src/app/platform.ts — the two
        // sides share no compiler, so this is the whole of the guarantee.
        assertTrue(RescanSignal.isRescanMessage("needsrescan"))
    }

    @Test
    fun rejectsEveryOtherPageMessage() {
        assertFalse(RescanSignal.isRescanMessage("heartbeat"))
        assertFalse(RescanSignal.isRescanMessage("micstart"))
        assertFalse(RescanSignal.isRescanMessage("log"))
    }

    @Test
    fun rejectsCaseVariantsRatherThanGuessing() {
        assertFalse(RescanSignal.isRescanMessage("needsRescan"))
        assertFalse(RescanSignal.isRescanMessage("NEEDSRESCAN"))
    }

    @Test
    fun rejectsMissingOrEmptyType() {
        assertFalse(RescanSignal.isRescanMessage(null))
        assertFalse(RescanSignal.isRescanMessage(""))
    }
}
