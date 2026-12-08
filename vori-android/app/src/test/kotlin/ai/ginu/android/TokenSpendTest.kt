package ai.ginu.android

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class TokenSpendTest {
    /** Feeds one heartbeat a second from [start]; returns the times at which observe() said spend. */
    private fun run(spend: TokenSpend, paired: List<Boolean>, start: Long = 1_000L): List<Long> =
        paired.mapIndexedNotNull { i, p ->
            val t = start + i * 1_000L
            if (spend.observe(p, t)) t else null
        }

    @Test
    fun spendsAfterTenContinuousSecondsOfPaired() {
        val spend = TokenSpend(tokenPending = true)
        // paired at t=1s..; the hold completes at the heartbeat 10 s after the first paired one.
        assertEquals(listOf(11_000L), run(spend, List(15) { true }))
        assertTrue(spend.spent)
    }

    @Test
    fun nineSecondsIsNotEnough() {
        val spend = TokenSpend(tokenPending = true)
        assertEquals(emptyList<Long>(), run(spend, List(10) { true }))
        assertFalse(spend.spent)
    }

    @Test
    fun pairedFalseRestartsTheClock() {
        val spend = TokenSpend(tokenPending = true)
        // 9 s paired, one unpaired heartbeat at t=10s, then paired again from t=11s.
        val beats = List(9) { true } + false + List(12) { true }
        assertEquals(listOf(21_000L), run(spend, beats))
    }

    @Test
    fun neverPairedNeverSpends() {
        val spend = TokenSpend(tokenPending = true)
        assertEquals(emptyList<Long>(), run(spend, List(60) { false }))
        assertFalse(spend.spent)
    }

    @Test
    fun spendsExactlyOnce() {
        val spend = TokenSpend(tokenPending = true)
        assertEquals(1, run(spend, List(40) { true }).size)
    }

    @Test
    fun nothingToSpendWithoutAPendingToken() {
        val spend = TokenSpend(tokenPending = false)
        assertTrue(spend.spent)
        assertEquals(emptyList<Long>(), run(spend, List(30) { true }))
    }

    @Test
    fun heartbeatGapsCountAsElapsedTime() {
        // Continuity is judged by the paired flag, not by heartbeat spacing:
        // two paired heartbeats 10 s apart with nothing between them spend.
        val spend = TokenSpend(tokenPending = true)
        assertFalse(spend.observe(true, 0L))
        assertTrue(spend.observe(true, 10_000L))
    }
}
