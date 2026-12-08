package ai.ginu.android

import ai.ginu.android.BatteryPolicy.Ask
import ai.ginu.android.BatteryPolicy.Device
import ai.ginu.android.BatteryPolicy.Stall
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class BatteryPolicyTest {
    private fun device(
        manufacturer: String? = "samsung",
        sdk: Int = 35,
        exempt: Boolean = false,
        canRequest: Boolean = true,
    ) = Device(sdk, manufacturer, exempt, canRequest)

    private val evidence = Stall(millis = 40_000, paired = true, screenOff = true, idle = true, silenced = false)

    // --- the manufacturer list ---

    @Test
    fun `every listed manufacturer matches, whatever the case Build reports`() {
        for (name in BatteryPolicy.KNOWN_KILLERS) {
            assertEquals(name, BatteryPolicy.knownKiller(name.uppercase()))
            assertEquals(name, BatteryPolicy.knownKiller(name.lowercase()))
            assertEquals(name, BatteryPolicy.knownKiller(" $name "))
        }
    }

    @Test
    fun `unknown manufacturers, empty and missing ones are not on the list`() {
        for (m in listOf("Google", "motorola", "Fairphone", "Sony", "unknown", "", null)) {
            assertNull(m, BatteryPolicy.knownKiller(m))
        }
    }

    @Test
    fun `a listed name inside a longer manufacturer does not match`() {
        assertNull(BatteryPolicy.knownKiller("Vivotek"))
        assertNull(BatteryPolicy.knownKiller("Samsung Electronics"))
        assertNull(BatteryPolicy.knownKiller("Honor Guard"))
    }

    // --- case 1: first session start ---

    @Test
    fun `first session start on a listed manufacturer asks, names it, and settles the question`() {
        val start = BatteryPolicy.atSessionStart(device("samsung"), settled = false)
        val ask = start.ask as Ask.Manufacturer
        assertEquals("Samsung", ask.name)
        assertTrue(ask.message.startsWith("Samsung phones can stop apps"))
        assertTrue(start.settle)
    }

    @Test
    fun `a settled manufacturer question is never raised again`() {
        val start = BatteryPolicy.atSessionStart(device("samsung"), settled = true)
        assertNull(start.ask)
        assertFalse(start.settle)
    }

    @Test
    fun `an unknown manufacturer is not asked at session start and nothing is settled`() {
        val start = BatteryPolicy.atSessionStart(device("Google"), settled = false)
        assertNull(start.ask)
        assertFalse(start.settle)
    }

    @Test
    fun `an already exempt app is not asked, and the question is settled`() {
        val start = BatteryPolicy.atSessionStart(device("Xiaomi", exempt = true), settled = false)
        assertNull(start.ask)
        assertTrue(start.settle)
    }

    @Test
    fun `below API 23 there is no setting, so nothing is asked or settled`() {
        val start = BatteryPolicy.atSessionStart(device("samsung", sdk = 22), settled = false)
        assertNull(start.ask)
        assertFalse(start.settle)
        assertEquals(BatteryPolicy.FIRST_SDK, 23)
        assertTrue(BatteryPolicy.atSessionStart(device("samsung", sdk = 23), settled = false).ask != null)
    }

    @Test
    fun `a phone with nothing to answer the request is not asked`() {
        val start = BatteryPolicy.atSessionStart(device("samsung", canRequest = false), settled = false)
        assertNull(start.ask)
        assertTrue(start.settle)
    }

    // --- case 2: the evidence rule ---

    @Test
    fun `a long stall with the screen off, not exempt, and idle is evidence`() {
        assertTrue(BatteryPolicy.isEvidence(evidence, exempt = false))
    }

    @Test
    fun `a silenced capture stands in for idle`() {
        assertTrue(BatteryPolicy.isEvidence(evidence.copy(idle = false, silenced = true), exempt = false))
    }

    @Test
    fun `each missing condition refuses the evidence`() {
        assertFalse("exempt", BatteryPolicy.isEvidence(evidence, exempt = true))
        assertFalse("not paired", BatteryPolicy.isEvidence(evidence.copy(paired = false), exempt = false))
        assertFalse("screen on", BatteryPolicy.isEvidence(evidence.copy(screenOff = false), exempt = false))
        assertFalse("neither idle nor silenced",
            BatteryPolicy.isEvidence(evidence.copy(idle = false, silenced = false), exempt = false))
        assertFalse("too short",
            BatteryPolicy.isEvidence(evidence.copy(millis = BatteryPolicy.STALL_MILLIS - 1), exempt = false))
        assertTrue("exactly the threshold",
            BatteryPolicy.isEvidence(evidence.copy(millis = BatteryPolicy.STALL_MILLIS), exempt = false))
    }

    @Test
    fun `pending evidence shows the card on any manufacturer, with the stall's length`() {
        for (m in listOf("Google", "samsung", null)) {
            val ask = BatteryPolicy.atForeground(device(m), pendingStallSeconds = 40) as Ask.Evidence
            assertEquals(40, ask.seconds)
            assertTrue(ask.message.startsWith("Android paused Ginu for 40 s while the screen was off."))
        }
    }

    @Test
    fun `no evidence, no card`() {
        assertNull(BatteryPolicy.atForeground(device("samsung"), pendingStallSeconds = null))
    }

    @Test
    fun `evidence is not shown once the app is exempt, the request can't be answered, or below API 23`() {
        assertNull(BatteryPolicy.atForeground(device(exempt = true), 40))
        assertNull(BatteryPolicy.atForeground(device(canRequest = false), 40))
        assertNull(BatteryPolicy.atForeground(device(sdk = 22), 40))
    }

    @Test
    fun `status line`() {
        assertEquals("Battery: optimised", BatteryPolicy.status(35, exempt = false))
        assertEquals("Battery: unrestricted", BatteryPolicy.status(35, exempt = true))
        assertEquals("Battery: no battery optimisation on this Android", BatteryPolicy.status(22, exempt = false))
    }

    // --- the stall watch ---

    @Test
    fun `the first heartbeat ends no gap, however late it comes`() {
        val watch = StallWatch()
        watch.screen(off = true)
        watch.idle(true)
        assertNull(watch.heartbeat(60_000, paired = true))
    }

    @Test
    fun `steady heartbeats are no stall`() {
        val watch = StallWatch()
        for (t in 0L..30_000L step 1_000L) assertNull(watch.heartbeat(t, paired = true))
    }

    @Test
    fun `a gap records the screen-off and idle that happened inside it`() {
        val watch = StallWatch()
        watch.heartbeat(0, paired = true)
        watch.screen(off = true)
        watch.idle(true)
        val stall = watch.heartbeat(40_000, paired = true)!!
        assertEquals(40_000, stall.millis)
        assertEquals(40, stall.seconds)
        assertTrue(stall.screenOff)
        assertTrue(stall.idle)
        assertFalse(stall.silenced)
    }

    @Test
    fun `a condition that started and ended inside the gap still counts`() {
        val watch = StallWatch()
        watch.heartbeat(0, paired = true)
        watch.idle(true)
        watch.screen(off = true)
        watch.idle(false)
        watch.screen(off = false)
        val stall = watch.heartbeat(20_000, paired = true)!!
        assertTrue(stall.screenOff)
        assertTrue(stall.idle)
    }

    @Test
    fun `a condition that ended before the gap began does not count`() {
        val watch = StallWatch()
        watch.heartbeat(0, paired = true)
        watch.screen(off = true)
        watch.idle(true)
        watch.screen(off = false)
        watch.idle(false)
        watch.heartbeat(1_000, paired = true) // a live heartbeat after both ended
        val stall = watch.heartbeat(30_000, paired = true)!!
        assertFalse(stall.screenOff)
        assertFalse(stall.idle)
        assertFalse(BatteryPolicy.isEvidence(stall, exempt = false))
    }

    @Test
    fun `a condition still holding carries into the next gap`() {
        val watch = StallWatch()
        watch.heartbeat(0, paired = true)
        watch.screen(off = true)
        watch.idle(true)
        watch.heartbeat(1_000, paired = true)
        val stall = watch.heartbeat(15_000, paired = true)!!
        assertTrue(stall.screenOff)
        assertTrue(stall.idle)
    }

    @Test
    fun `silenced counts for one gap only`() {
        val watch = StallWatch()
        watch.heartbeat(0, paired = true)
        watch.captureSilenced()
        assertTrue(watch.heartbeat(12_000, paired = true)!!.silenced)
        assertFalse(watch.heartbeat(24_000, paired = true)!!.silenced)
    }

    @Test
    fun `a gap is judged by the page state it went silent in`() {
        val watch = StallWatch()
        watch.screen(off = true)
        watch.idle(true)
        watch.heartbeat(0, paired = false)          // the passcode screen, nothing live
        val throttled = watch.heartbeat(15_000, paired = true)!!
        assertFalse(throttled.paired)
        assertFalse(BatteryPolicy.isEvidence(throttled, exempt = false))

        val live = watch.heartbeat(45_000, paired = false)!!  // silent while paired
        assertTrue(live.paired)
        assertTrue(BatteryPolicy.isEvidence(live, exempt = false))
    }

    @Test
    fun `a gap just under the threshold is no stall`() {
        val watch = StallWatch()
        watch.heartbeat(0, paired = true)
        watch.screen(off = true)
        watch.idle(true)
        assertNull(watch.heartbeat(BatteryPolicy.STALL_MILLIS - 1, paired = true))
    }
}
