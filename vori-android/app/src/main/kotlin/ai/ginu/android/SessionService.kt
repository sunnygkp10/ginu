package ai.ginu.android

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import ai.ginu.android.SessionPolicy.Command

/**
 * The foreground service that keeps a session alive with the activity
 * stopped and the screen off (§7.1), and carries the session notification
 * (§8). Started by `SessionActivity` once `RECORD_AUDIO` is granted, while it
 * is in front; stopped by End, by swipe-away, or by the activity finishing.
 */
class SessionService : Service() {
    private var sessionUrl: Uri? = null
    private var foreground = false
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null

    /**
     * §7.3 R22: the screen pair, registered here so it arrives whether or not
     * the activity is up. Also the Doze transitions, for R21's stall watch.
     */
    private val screenReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            when (intent.action) {
                Intent.ACTION_SCREEN_OFF -> {
                    SessionHub.stalls.screen(off = true)
                    Diagnostics.log("→ screen locked")
                    SessionHub.page?.reportLifecycle("native_screen_locked")
                }
                Intent.ACTION_SCREEN_ON -> SessionHub.stalls.screen(off = false)
                Intent.ACTION_USER_PRESENT -> {
                    Diagnostics.log("← screen unlocked")
                    SessionHub.page?.reportLifecycle("native_screen_unlocked")
                }
                PowerManager.ACTION_DEVICE_IDLE_MODE_CHANGED -> {
                    val idle = getSystemService(PowerManager::class.java).isDeviceIdleMode
                    SessionHub.stalls.idle(idle)
                    Diagnostics.log(if (idle) "→ device idle (Doze)" else "← device idle over")
                }
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel(CHANNEL, "Session", NotificationManager.IMPORTANCE_LOW).apply {
                description = "Shows while a Ginu session is live"
                setShowBadge(false)
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            })
        registerReceiver(screenReceiver, IntentFilter().apply {
            addAction(Intent.ACTION_SCREEN_OFF)
            addAction(Intent.ACTION_SCREEN_ON)
            addAction(Intent.ACTION_USER_PRESENT)
            addAction(PowerManager.ACTION_DEVICE_IDLE_MODE_CHANGED)
        })
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val command = SessionPolicy.command(intent?.action, restarted = intent == null)
        if (command == null) {
            Diagnostics.log("session service: ignoring unknown action ${intent?.action}")
            return START_NOT_STICKY
        }
        if (command == Command.START) {
            sessionUrl = intent?.data ?: sessionUrl
            if (!goForeground()) return START_NOT_STICKY
            acquireLocks()
            val power = getSystemService(PowerManager::class.java)
            SessionHub.stalls.screen(off = !power.isInteractive)
            SessionHub.stalls.idle(power.isDeviceIdleMode)
        }
        apply(command)
        return START_NOT_STICKY
    }

    /** Swipe-away ends the session: the WebView belongs to the task that just went. */
    override fun onTaskRemoved(rootIntent: Intent?) {
        apply(Command.TASK_REMOVED)
    }

    override fun onDestroy() {
        releaseLocks()
        unregisterReceiver(screenReceiver)
        Diagnostics.log("session service stopped")
        super.onDestroy()
    }

    private fun apply(command: Command) {
        val decision = SessionPolicy.decide(command, SessionHub.muted)
        SessionHub.muted = decision.muted
        if (decision.sendMuteToPage) {
            val page = SessionHub.page
            Diagnostics.log("mute ${if (decision.muted) "on" else "off"} from the notification — " +
                if (page != null) "sending setMuted(${decision.muted}) to the page" else "no session page to tell")
            page?.applyMute(decision.muted)
        }
        if (decision.refreshNotification && foreground) {
            getSystemService(NotificationManager::class.java).notify(NOTIFICATION_ID, notification())
        }
        if (decision.end) end(command)
    }

    private fun end(command: Command) {
        val why = when (command) {
            Command.TASK_REMOVED -> "the app was swiped away"
            Command.RESTARTED_WITHOUT_SESSION -> "restarted by the system with no session"
            else -> "End from the notification"
        }
        Diagnostics.log("session ending: $why")
        SessionHub.muted = false
        releaseLocks()
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        foreground = false
        stopSelf()
        SessionHub.page?.finishSession()
    }

    /**
     * Android 14+ refuses a microphone-type start unless the app is in front
     * and holds `RECORD_AUDIO` (A10); the activity only starts us then. If it
     * still refuses, the session runs without the service rather than crash.
     */
    private fun goForeground(): Boolean {
        if (foreground) return true
        val types = SessionPolicy.serviceTypes(Build.VERSION.SDK_INT)
        return try {
            ServiceCompat.startForeground(this, NOTIFICATION_ID, notification(), types)
            foreground = true
            Diagnostics.log("session service in the foreground (types ${SessionPolicy.describeTypes(types)})")
            true
        } catch (e: Exception) {
            Diagnostics.log("session service refused the foreground (types " +
                "${SessionPolicy.describeTypes(types)}): $e — no background session")
            stopSelf()
            false
        }
    }

    private fun notification(): Notification {
        val muted = SessionHub.muted
        val open = Intent(this, SessionActivity::class.java).apply {
            data = sessionUrl
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_REORDER_TO_FRONT
        }
        return NotificationCompat.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_stat_ginu)
            .setContentTitle(SessionPolicy.title(muted))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .setContentIntent(PendingIntent.getActivity(this, 0, open, PENDING_FLAGS))
            .addAction(0, SessionPolicy.muteLabel(muted), serviceIntent(SessionPolicy.ACTION_MUTE, 1))
            .addAction(0, "End", serviceIntent(SessionPolicy.ACTION_END, 2))
            .build()
    }

    private fun serviceIntent(action: String, requestCode: Int): PendingIntent =
        PendingIntent.getService(this, requestCode,
            Intent(this, SessionService::class.java).setAction(action), PENDING_FLAGS)

    private fun acquireLocks() {
        if (wakeLock == null) {
            wakeLock = getSystemService(PowerManager::class.java)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "ginu:session")
                .apply { setReferenceCounted(false); acquire() }
        }
        if (wifiLock == null) {
            @Suppress("DEPRECATION")
            wifiLock = (applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager)
                .createWifiLock(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, "ginu:session")
                .apply { setReferenceCounted(false); acquire() }
        }
        Diagnostics.log("locks held: partial wake lock, low-latency Wi-Fi lock")
    }

    private fun releaseLocks() {
        if (wakeLock == null && wifiLock == null) return
        wakeLock?.takeIf { it.isHeld }?.release()
        wifiLock?.takeIf { it.isHeld }?.release()
        wakeLock = null
        wifiLock = null
        Diagnostics.log("locks released")
    }

    companion object {
        private const val CHANNEL = "session"
        private const val NOTIFICATION_ID = 1
        private const val PENDING_FLAGS = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
    }
}
