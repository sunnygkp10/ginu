package ai.ginu.android

/**
 * The home carousel's decisions, kept free of Android types so the JVM tests
 * can pin them: which slide comes next, and when the screen may move by
 * itself.
 */
object CarouselPolicy {
    /** One slide's dwell time before the auto-advance. */
    const val SLIDE_MS = 6000L

    /** The slow crossfade between slides, and the quicker one after a swipe. */
    const val AUTO_FADE_MS = 1400L
    const val SWIPE_FADE_MS = 600L

    /** The slide home last showed, so a screen that borrows the backdrop (About loading) matches it. */
    @Volatile var lastShown = 0

    fun next(index: Int, count: Int): Int = if (count <= 0) 0 else (index + 1) % count

    fun previous(index: Int, count: Int): Int = if (count <= 0) 0 else (index - 1 + count) % count

    /**
     * The system's "remove animations" switch sets the animator duration scale
     * to 0; honour it with a still first slide. A screen reader user is also
     * left in charge of the pace: a slide that changes under TalkBack's focus
     * is disorienting.
     */
    fun autoAdvances(animatorScale: Float, touchExploration: Boolean): Boolean =
        animatorScale > 0f && !touchExploration

    /** Swiping still works with animations removed; the change is just instant. */
    fun fadeMillis(base: Long, animatorScale: Float): Long =
        if (animatorScale <= 0f) 0L else base

    /** A drag counts as a swipe past this distance (dp), horizontal and dominant. */
    const val SWIPE_DP = 40

    fun isSwipe(dxPx: Float, dyPx: Float, thresholdPx: Float): Boolean =
        kotlin.math.abs(dxPx) >= thresholdPx && kotlin.math.abs(dxPx) > kotlin.math.abs(dyPx)
}
