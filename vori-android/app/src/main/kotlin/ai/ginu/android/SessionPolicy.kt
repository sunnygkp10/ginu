package ai.ginu.android

import android.content.pm.ServiceInfo

/**
 * The session service's decisions (§7.1, §8), kept free of Android state so
 * they run as plain JVM tests. `SessionService` only carries them out.
 */
object SessionPolicy {
    const val ACTION_START = "ai.ginu.android.action.START"
    const val ACTION_MUTE = "ai.ginu.android.action.MUTE"
    const val ACTION_END = "ai.ginu.android.action.END"

    enum class Command { START, MUTE, END, TASK_REMOVED, RESTARTED_WITHOUT_SESSION }

    /**
     * What an intent reaching `onStartCommand` means. A null intent is the
     * system re-creating a service whose process died; the WebView died with
     * it, so there is no session left to serve.
     */
    fun command(action: String?, restarted: Boolean): Command? = when {
        restarted -> Command.RESTARTED_WITHOUT_SESSION
        action == ACTION_START -> Command.START
        action == ACTION_MUTE -> Command.MUTE
        action == ACTION_END -> Command.END
        else -> null
    }

    data class Decision(
        val muted: Boolean,
        /** The notification must be re-posted: its title or its Mute label changed. */
        val refreshNotification: Boolean,
        /** Send `__voriNative.setMuted(muted)` to the page. */
        val sendMuteToPage: Boolean,
        /** Stop the service, release the locks and finish the session activity. */
        val end: Boolean,
    )

    fun decide(command: Command, muted: Boolean): Decision = when (command) {
        Command.START -> Decision(muted, refreshNotification = false, sendMuteToPage = false, end = false)
        Command.MUTE -> Decision(!muted, refreshNotification = true, sendMuteToPage = true, end = false)
        Command.END, Command.TASK_REMOVED, Command.RESTARTED_WITHOUT_SESSION ->
            Decision(muted, refreshNotification = false, sendMuteToPage = false, end = true)
    }

    /**
     * The notification title is the health title (§8). Until the health
     * monitor lands (piece 5) the only verdicts the service knows are live
     * and muted.
     */
    fun title(muted: Boolean): String = if (muted) "Ginu · muted" else "Ginu"

    fun muteLabel(muted: Boolean): String = if (muted) "Unmute" else "Mute"

    /**
     * §7.1: microphone keeps capture alive in the background, mediaPlayback
     * keeps the process foreground while muted or while the reply plays. The
     * microphone type only exists from API 30; on API 29 background capture
     * is not restricted, so mediaPlayback alone is enough there.
     */
    fun serviceTypes(sdk: Int): Int =
        if (sdk >= 30) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE or ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
        } else {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
        }

    fun describeTypes(types: Int): String = buildList {
        if (types and ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE != 0) add("microphone")
        if (types and ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK != 0) add("mediaPlayback")
    }.joinToString("|")
}
