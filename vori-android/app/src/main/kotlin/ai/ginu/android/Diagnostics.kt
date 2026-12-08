package ai.ginu.android

import android.content.Context
import android.util.Log
import java.io.File
import java.io.RandomAccessFile
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Every line goes to logcat under tag `ginu` and to `files/ginu.log` (§9).
 * The file is the copy to trust — logcat drops lines under load — and a
 * debug build reads it with `adb shell run-as ai.ginu.android cat files/ginu.log`.
 * It is a ring: past [LIMIT] bytes, the oldest half is dropped.
 */
object Diagnostics {
    private const val TAG = "ginu"
    private const val LIMIT = 1L shl 20

    private var file: File? = null
    private val stamp = SimpleDateFormat("yyyy-MM-dd HH:mm:ss.SSS", Locale.US)

    fun init(context: Context) {
        file = File(context.filesDir, "ginu.log")
    }

    @Synchronized
    fun log(message: String) {
        Log.i(TAG, message)
        val f = file ?: return
        try {
            f.appendText("${stamp.format(Date())} $message\n")
            if (f.length() > LIMIT) trim(f)
        } catch (e: Exception) {
            Log.w(TAG, "ginu.log write failed: $e")
        }
    }

    /** Keeps the newest half, starting at a line boundary. */
    private fun trim(f: File) {
        val keep = ByteArray((LIMIT / 2).toInt())
        RandomAccessFile(f, "r").use { raf ->
            raf.seek(raf.length() - keep.size)
            raf.readFully(keep)
        }
        val firstLine = keep.indexOf('\n'.code.toByte()) + 1
        f.writeBytes(keep.copyOfRange(firstLine, keep.size))
    }
}
