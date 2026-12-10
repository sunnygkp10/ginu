package ai.ginu.android

/**
 * What [SessionActivity] may load. The activity is exported, so its address
 * can come from any app, and the page at it is given the microphone.
 */
object SessionTarget {
    private const val GINU = "https://remote.ginu.ai"
    private val ORIGIN = Regex("^([a-z][a-z0-9+.-]*://[^/?#\\\\]+)", RegexOption.IGNORE_CASE)

    /** The session to open for [raw], or null when it is neither Ginu's own
     *  address nor the one this phone is paired to. No address means Ginu's. */
    fun of(raw: String?, stored: Pairing?): Pairing? {
        if (raw == null) return Pairing(GINU, null)
        val asked = PairingParser.parse(raw) ?: return null
        return asked.takeIf { it.origin == GINU || it.origin == stored?.origin }
    }

    /** Is [url] exactly on [origin]? Not a prefix test: an origin ends where
     *  its host and port do. */
    fun sameOrigin(url: String, origin: String): Boolean =
        ORIGIN.find(url)?.value?.lowercase() == origin
}
