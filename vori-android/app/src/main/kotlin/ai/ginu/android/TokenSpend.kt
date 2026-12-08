package ai.ginu.android

/**
 * R9 and A17: when the pairing token may be forgotten.
 *
 * The page reports `paired: true` once `localStorage['vori.credential']`
 * exists, but Chromium commits localStorage to disk a few seconds later. A
 * force-kill inside that window loses the credential, and if the token were
 * already gone the next launch would open a bare `/r` with nothing to rejoin
 * on. So the token is spent only after `paired` has read true continuously
 * for [holdMillis]; any heartbeat with `paired: false` restarts the clock.
 *
 * Pure: the caller passes a monotonic clock reading with every heartbeat.
 */
class TokenSpend(
    tokenPending: Boolean,
    private val holdMillis: Long = HOLD_MILLIS,
) {
    var spent: Boolean = !tokenPending
        private set

    private var pairedSince: Long? = null

    /** True exactly once: on the heartbeat that completes the hold. */
    fun observe(paired: Boolean, nowMillis: Long): Boolean {
        if (spent) return false
        if (!paired) {
            pairedSince = null
            return false
        }
        val since = pairedSince ?: nowMillis.also { pairedSince = it }
        if (nowMillis - since < holdMillis) return false
        spent = true
        return true
    }

    companion object {
        const val HOLD_MILLIS = 10_000L
    }
}
