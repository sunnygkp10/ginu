package ai.ginu.android

import android.content.Context
import android.content.SharedPreferences

data class Pairing(
    val origin: String,
    /** The unspent pairing token, or null once the page holds a credential. */
    val token: String?
) {
    /** A pending token opens `/r/<token>`; after it is spent the page rejoins on its credential at `/r`. */
    val sessionUrl: String
        get() = if (token.isNullOrEmpty()) "$origin/r" else "$origin/r/$token"
}

object PairingStore {
    private const val PREFS_NAME = "pairing"
    private const val KEY_ORIGIN = "origin"
    private const val KEY_TOKEN = "pendingToken"

    fun read(context: Context): Pairing? {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val origin = prefs.getString(KEY_ORIGIN, null) ?: return null
        return Pairing(origin, prefs.getString(KEY_TOKEN, null))
    }

    fun save(context: Context, pairing: Pairing) {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        prefs.edit()
            .putString(KEY_ORIGIN, pairing.origin)
            .putString(KEY_TOKEN, pairing.token)
            .commit()
    }

    /** R9: forget the token, keep the origin. */
    fun spendToken(context: Context) {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        prefs.edit().remove(KEY_TOKEN).commit()
    }

    fun clear(context: Context) {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        prefs.edit().clear().commit()
    }
}

/**
 * R3, and the one gate every pairing passes through: the typed field, a scanned
 * QR (piece 7) and the debug `vori.pair` extra all call [parse], and nothing
 * else decides what counts as a pairing link.
 *
 * Accepted: `https://host/r/<token>`, `https://host/r?t=<token>`, and a bare
 * `https://host` (or `/r`) with no token. `http` is allowed for LAN testing and
 * a port survives into the origin. Anything else is refused rather than
 * guessed at — including any other https link, so a restaurant menu or a
 * Wi-Fi code scanned by mistake never becomes the origin the app loads.
 */
object PairingParser {
    /** `secrets.token_urlsafe` (vori/remote/lifecycle.py) mints from this set. */
    private val TOKEN = Regex("[A-Za-z0-9_-]+")

    fun parse(input: String): Pairing? {
        val trimmed = input.trim()
        if (trimmed.isEmpty()) return null
        val uri = try {
            java.net.URI(trimmed)
        } catch (e: java.net.URISyntaxException) {
            return null
        }
        if (uri.isOpaque) return null
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme != "https" && scheme != "http") return null
        val host = uri.host
        if (host.isNullOrEmpty() || uri.rawUserInfo != null) return null
        if (uri.rawFragment != null) return null

        val parts = (uri.rawPath ?: "").split("/").filter { it.isNotEmpty() }
        val query = uri.rawQuery?.split("&")?.filter { it.isNotEmpty() } ?: emptyList()
        val token: String? = when {
            parts.isEmpty() && query.isEmpty() -> null
            parts == listOf("r") && query.isEmpty() -> null
            parts == listOf("r") && query.size == 1 && query[0].startsWith("t=") -> query[0].substring(2)
            parts.size == 2 && parts[0] == "r" && query.isEmpty() -> parts[1]
            else -> return null
        }
        if (token != null && !TOKEN.matches(token)) return null

        val port = if (uri.port == -1) "" else ":${uri.port}"
        return Pairing("$scheme://${host.lowercase()}$port", token)
    }
}
