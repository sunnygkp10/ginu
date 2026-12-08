package ai.ginu.android

/**
 * The in-process link between `SessionService` and the live
 * `SessionActivity`. The service owns the notification and the locks, the
 * activity owns the WebView; neither can do the other's job, and both run on
 * the main thread of one process, so a plain registry is all the plumbing
 * needed. Main thread only.
 */
object SessionHub {
    /** What the service asks of the page's side of the session. */
    interface Page {
        /** Sends `__voriNative.setMuted(muted)` into the page. */
        fun applyMute(muted: Boolean)

        /** One of `audiotel.ts`'s four lifecycle literals. */
        fun reportLifecycle(transition: String)

        /** The session is over: finish, so the WebView and its peer connection close. */
        fun finishSession()
    }

    /** The live session activity, or null while none exists. */
    var page: Page? = null

    /**
     * The session's mute state. It belongs to the session, not to either
     * component: it outlives a renderer rebuild or a reload, and a page that
     * loads while muted is told so. Cleared when the session ends.
     */
    var muted: Boolean = false

    /**
     * R21's stall watch (§7.4). The service feeds it the screen and idle
     * state, the activity feeds it heartbeats. Replaced for each new session
     * page, so one session's last heartbeat never opens a gap in the next.
     */
    var stalls: StallWatch = StallWatch()
}
