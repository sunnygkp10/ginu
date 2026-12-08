package ai.ginu.android

import android.content.Context

/**
 * The R21 decision (§7.4), kept free of Android state so it runs as plain
 * JVM tests. No exemption prompt on install or first launch. Ginu asks for
 * `ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` in exactly two cases, each
 * with a one-line reason on a card, never as a bare system dialog:
 *
 * 1. the first session start on a manufacturer known to kill foreground
 *    services — once, ever;
 * 2. on any phone, after evidence: the page stalled while paired, the
 *    screen was off, the app wasn't exempt, and the device was idle or the
 *    capture was silenced. The card waits for the next time the app is in
 *    front; a dismissed card doesn't come back until there is new evidence.
 */
object BatteryPolicy {
    /**
     * Matched on `Build.MANUFACTURER`, case-insensitively and whole, never as
     * a substring. The names at the top of dontkillmyapp.com's Android list.
     */
    val KNOWN_KILLERS = listOf(
        "Samsung", "Xiaomi", "Redmi", "POCO", "OnePlus", "Oppo", "Realme",
        "Vivo", "Huawei", "Honor", "Meizu", "Asus",
    )

    /** Doze, App Standby and the exemption all arrived in Android 6 (API 23). */
    const val FIRST_SDK = 23

    /**
     * A page-heartbeat gap at least this long is a stall. The heartbeat is
     * 1 s; ten missed in a row is a lost sentence, and no ordinary hiccup
     * gets there.
     */
    const val STALL_MILLIS = 10_000L

    data class Device(
        val sdk: Int,
        val manufacturer: String?,
        /** `PowerManager.isIgnoringBatteryOptimizations` for this package. */
        val exempt: Boolean,
        /** Something on this phone answers the request intent. */
        val canRequest: Boolean,
    )

    sealed class Ask(val message: String) {
        class Manufacturer(val name: String) : Ask(
            "$name phones can stop apps while the screen is off, even during a session. " +
                "Letting Ginu run unrestricted takes it out of Android's battery limits."
        )

        class Evidence(val seconds: Int) : Ask(
            "Android paused Ginu for $seconds s while the screen was off. " +
                "Letting Ginu run unrestricted takes it out of Android's battery limits."
        )
    }

    /** The display name if [manufacturer] is on the list, else null. */
    fun knownKiller(manufacturer: String?): String? {
        val m = manufacturer?.trim() ?: return null
        return KNOWN_KILLERS.firstOrNull { it.equals(m, ignoreCase = true) }
    }

    /** Whether there is anything to ask for at all on this phone right now. */
    fun askable(device: Device): Boolean =
        device.sdk >= FIRST_SDK && !device.exempt && device.canRequest

    data class Start(
        val ask: Ask?,
        /** Record the manufacturer question as settled; it is never raised again. */
        val settle: Boolean,
    )

    /**
     * Case 1. On a listed manufacturer the first session start settles the
     * question: the card asks, or the app is already exempt and there is
     * nothing to ask. Either way it is never raised again. An unlisted
     * manufacturer settles nothing; only evidence can ask there.
     */
    fun atSessionStart(device: Device, settled: Boolean): Start {
        if (settled || device.sdk < FIRST_SDK) return Start(null, settle = false)
        val name = knownKiller(device.manufacturer) ?: return Start(null, settle = false)
        return if (askable(device)) Start(Ask.Manufacturer(name), settle = true) else Start(null, settle = true)
    }

    /** A heartbeat gap, as [StallWatch] saw it. */
    data class Stall(
        val millis: Long,
        /**
         * The heartbeat before the gap said `paired` (the page holds a relay
         * credential). An unpaired page — the passcode screen — has nothing
         * live in it, and Chromium throttles a hidden page like that about a
         * minute after it is hidden (emulator). That gap is
         * Chromium's, not Android's, and no exemption changes it. `paired`
         * is the best the page reports today; it doesn't prove a call was
         * connected.
         */
        val paired: Boolean,
        val screenOff: Boolean,
        val idle: Boolean,
        val silenced: Boolean,
    ) {
        val seconds: Int get() = (millis / 1000).toInt()
    }

    /** Case 2's evidence rule: every condition, none of them optional. */
    fun isEvidence(stall: Stall, exempt: Boolean): Boolean =
        stall.millis >= STALL_MILLIS && stall.paired && stall.screenOff && !exempt &&
            (stall.idle || stall.silenced)

    /**
     * The card for pending evidence, the next time the app is in front. Null
     * when there is none, or when there is nothing to ask for any more (the
     * app became exempt, or the phone can't take the request) — the caller
     * then drops the evidence, as it does when the card is dismissed.
     */
    fun atForeground(device: Device, pendingStallSeconds: Int?): Ask? {
        val seconds = pendingStallSeconds ?: return null
        return if (askable(device)) Ask.Evidence(seconds) else null
    }

    /** The status line (§7.4); the controls sheet shows it once piece 5 builds the sheet. */
    fun status(sdk: Int, exempt: Boolean): String = when {
        sdk < FIRST_SDK -> "Battery: no battery optimisation on this Android"
        exempt -> "Battery: unrestricted"
        else -> "Battery: optimised"
    }
}

/**
 * Watches the page heartbeat for gaps and remembers what the phone was doing
 * during each one. A condition counts if it held at any moment of the gap:
 * each flag is set when the condition starts and, at each heartbeat, reset to
 * whether it still holds. Times are `SystemClock.elapsedRealtime()`, which
 * keeps counting through deep sleep. Main thread only.
 */
class StallWatch(private val stallMillis: Long = BatteryPolicy.STALL_MILLIS) {
    private var lastHeartbeat: Long? = null
    private var lastPaired = false
    private var screenOffNow = false
    private var idleNow = false
    private var screenOffSeen = false
    private var idleSeen = false
    private var silencedSeen = false

    fun screen(off: Boolean) {
        screenOffNow = off
        if (off) screenOffSeen = true
    }

    fun idle(idle: Boolean) {
        idleNow = idle
        if (idle) idleSeen = true
    }

    /** For native capture's silenced callback (piece 4). */
    fun captureSilenced() {
        silencedSeen = true
    }

    /**
     * A stall if this heartbeat ends a gap of at least `stallMillis` since
     * the previous one. The first heartbeat of a session ends no gap: a page
     * still loading behind the permission dialog hasn't stalled. [paired] is
     * this heartbeat's own; the gap is judged by the one before it, the
     * state the page went silent in.
     */
    fun heartbeat(now: Long, paired: Boolean): BatteryPolicy.Stall? {
        val previous = lastHeartbeat
        val stall = if (previous != null && now - previous >= stallMillis) {
            BatteryPolicy.Stall(now - previous, lastPaired, screenOffSeen, idleSeen, silencedSeen)
        } else {
            null
        }
        lastHeartbeat = now
        lastPaired = paired
        screenOffSeen = screenOffNow
        idleSeen = idleNow
        silencedSeen = false
        return stall
    }
}

/** What R21 remembers between launches, in private `SharedPreferences`. */
object BatteryStore {
    private const val FILE = "battery"
    private const val SETTLED = "manufacturer_settled"
    private const val PENDING = "pending_stall_seconds"

    private fun prefs(context: Context) = context.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    fun manufacturerSettled(context: Context): Boolean = prefs(context).getBoolean(SETTLED, false)

    fun settleManufacturer(context: Context) {
        prefs(context).edit().putBoolean(SETTLED, true).apply()
    }

    fun pendingStall(context: Context): Int? =
        prefs(context).getInt(PENDING, 0).takeIf { it > 0 }

    /** Until the card is answered, the longest stall is the one it names. */
    fun recordStall(context: Context, seconds: Int) {
        val longest = maxOf(seconds, pendingStall(context) ?: 0).coerceAtLeast(1)
        prefs(context).edit().putInt(PENDING, longest).apply()
    }

    fun clearStall(context: Context) {
        prefs(context).edit().remove(PENDING).apply()
    }
}
