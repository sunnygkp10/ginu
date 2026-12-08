package ai.ginu.android

import android.content.pm.ServiceInfo
import ai.ginu.android.SessionPolicy.Command
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SessionPolicyTest {
    @Test
    fun `intent actions map to commands`() {
        assertEquals(Command.START, SessionPolicy.command(SessionPolicy.ACTION_START, restarted = false))
        assertEquals(Command.MUTE, SessionPolicy.command(SessionPolicy.ACTION_MUTE, restarted = false))
        assertEquals(Command.END, SessionPolicy.command(SessionPolicy.ACTION_END, restarted = false))
        assertNull(SessionPolicy.command("something.else", restarted = false))
    }

    @Test
    fun `a system restart without an intent ends the session`() {
        val command = SessionPolicy.command(null, restarted = true)
        assertEquals(Command.RESTARTED_WITHOUT_SESSION, command)
        assertTrue(SessionPolicy.decide(command!!, muted = false).end)
    }

    @Test
    fun `mute toggles and reaches both the page and the notification`() {
        val first = SessionPolicy.decide(Command.MUTE, muted = false)
        assertTrue(first.muted)
        assertTrue(first.sendMuteToPage)
        assertTrue(first.refreshNotification)
        assertFalse(first.end)

        val second = SessionPolicy.decide(Command.MUTE, muted = first.muted)
        assertFalse(second.muted)
        assertTrue(second.sendMuteToPage)
    }

    @Test
    fun `end and swipe-away end the session and keep the mute state`() {
        for (command in listOf(Command.END, Command.TASK_REMOVED)) {
            val d = SessionPolicy.decide(command, muted = true)
            assertTrue(d.end)
            assertTrue(d.muted)
            assertFalse(d.sendMuteToPage)
        }
    }

    @Test
    fun `start neither ends nor changes mute`() {
        val d = SessionPolicy.decide(Command.START, muted = true)
        assertTrue(d.muted)
        assertFalse(d.end)
        assertFalse(d.sendMuteToPage)
    }

    @Test
    fun `title and action label follow the mute state`() {
        assertEquals("Ginu", SessionPolicy.title(muted = false))
        assertEquals("Ginu · muted", SessionPolicy.title(muted = true))
        assertEquals("Mute", SessionPolicy.muteLabel(muted = false))
        assertEquals("Unmute", SessionPolicy.muteLabel(muted = true))
    }

    @Test
    fun `both service types from API 30, media playback only on API 29`() {
        val both = ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE or ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
        assertEquals(both, SessionPolicy.serviceTypes(35))
        assertEquals(both, SessionPolicy.serviceTypes(30))
        assertEquals(ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK, SessionPolicy.serviceTypes(29))
        assertEquals("microphone|mediaPlayback", SessionPolicy.describeTypes(both))
    }
}
