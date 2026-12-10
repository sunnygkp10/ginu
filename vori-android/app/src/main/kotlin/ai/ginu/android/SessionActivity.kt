package ai.ginu.android

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Rect
import android.media.AudioAttributes
import android.media.AudioManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.ViewGroup
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.WindowManager
import android.widget.FrameLayout
import android.webkit.PermissionRequest
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebResourceError
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.SystemBarStyle
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.lifecycle.Lifecycle
import androidx.core.content.ContextCompat
import org.json.JSONObject

class SessionActivity : ComponentActivity(), SessionHub.Page {
    private lateinit var webView: WebView
    private lateinit var root: FrameLayout
    private lateinit var loader: PageLoader
    private lateinit var batteryCard: BatteryCard
    private var sessionUrl: String = ""
    private var sessionOrigin: String = ""

    private lateinit var tokenSpend: TokenSpend
    private var heartbeats = 0
    private var lastHeartbeatAt = SystemClock.elapsedRealtime()
    private var pageFrozenReported = false
    private val main = Handler(Looper.getMainLooper())

    /** Set the instant a rescan is handed off, so a second `needsrescan`
     *  racing the `finish()` below can never start a second PairingActivity. */
    private var rescanHandled = false

    /**
     * The page-liveness clock (§6.3, §7.2). Run by the OS, not the page: a
     * frozen renderer cannot send the heartbeat that would say so. Reported
     * once per freeze, and only once the page has sent a first heartbeat: a
     * page still loading behind the permission dialog is not frozen.
     */
    private val livenessCheck = object : Runnable {
        override fun run() {
            val idle = SystemClock.elapsedRealtime() - lastHeartbeatAt
            if (heartbeats > 0 && idle >= PAGE_FREEZE_MILLIS && !pageFrozenReported) {
                pageFrozenReported = true
                Diagnostics.log("page frozen: no heartbeat for ${idle / 1000}s")
            }
            main.postDelayed(this, PAGE_FREEZE_MILLIS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        // Edge-to-edge (matching vori-ios: the WebView draws behind the
        // status bar rather than below a separate, differently-coloured
        // strip). `dark()` on both bars picks light icons for a dark
        // theme — the Android equivalent of SessionViewController's own
        // `.lightContent`. Real window insets now reach the WebView
        // undisturbed (nothing here consumes them first), which is what
        // lets vori-web's own `env(safe-area-inset-*)` — already used by
        // PairGate and its screens, gated on index.html's
        // `viewport-fit=cover` — see anything but zero.
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
        )
        super.onCreate(savedInstanceState)

        val stored = PairingStore.read(this)
        val target = SessionTarget.of(intent.dataString, stored)
        if (target == null) {
            // Another app's address, or a link that isn't a session.
            Diagnostics.log("session refused: not the paired address")
            startActivity(Intent(this, MainActivity::class.java))
            finish()
            return
        }
        sessionUrl = target.sessionUrl
        sessionOrigin = target.origin
        tokenSpend = TokenSpend(tokenPending = stored?.origin == sessionOrigin && stored.token != null)
        Diagnostics.log("session opening $sessionOrigin (token ${if (tokenSpend.spent) "spent" else "pending"})")

        // R20: Android drops it by itself while the window is not visible.
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)
        webView = buildWebView()
        root = FrameLayout(this)
        root.addView(webView, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        loader = PageLoader(this).apply { onRetry = { begin(); webView.loadUrl(sessionUrl) } }
        root.addView(loader, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        loader.begin()
        batteryCard = BatteryCard(this, root)
        setContentView(root)
        SessionHub.page = this
        // A new session page: gaps are measured from its first heartbeat.
        SessionHub.stalls = StallWatch()

        // §8 R32: mic granted → the service, then the page; denied → the page
        // anyway, with no background session. A denied notification permission
        // doesn't stop the service; the notification just isn't shown.
        val requestPermissionLauncher = registerForActivityResult(
            ActivityResultContracts.RequestMultiplePermissions()
        ) { grants ->
            val mic = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
                PackageManager.PERMISSION_GRANTED
            val notifications = Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
                ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) ==
                PackageManager.PERMISSION_GRANTED
            Diagnostics.log("permissions: microphone ${if (mic) "granted" else "denied"}, " +
                "notifications ${if (notifications) "granted" else "denied"} (asked: ${grants.keys.joinToString()})")
            if (mic) {
                ContextCompat.startForegroundService(this, Intent(this, SessionService::class.java)
                    .setAction(SessionPolicy.ACTION_START)
                    .setData(Uri.parse(sessionUrl)))
                askAtSessionStart()
            } else {
                Diagnostics.log("no microphone — no session service")
            }
            webView.loadUrl(sessionUrl)
        }

        requestPermissionLauncher.launch(
            arrayOf(
                Manifest.permission.RECORD_AUDIO,
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    Manifest.permission.POST_NOTIFICATIONS
                } else {
                    ""
                }
            ).filter { it.isNotEmpty() }.toTypedArray()
        )

        main.postDelayed(livenessCheck, PAGE_FREEZE_MILLIS)

        // §7.1: Back at the session root shouldn't end a conversation. Phone
        // layout v2: inside the app, back first asks the page —
        // `window.__ginuBack()` goes to the parent page and answers "true", or
        // answers "false" on Home — and only then, on anything else (a page
        // with no hook, a dead renderer), does it background the app as before.
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (!::webView.isInitialized) {
                    moveTaskToBack(true)
                    return
                }
                webView.evaluateJavascript(
                    "window.__ginuBack ? String(window.__ginuBack()) : 'false'"
                ) { result ->
                    if (result.trim('"') != "true") moveTaskToBack(true)
                }
            }
        })
    }

    /** One WebView, fully wired. Also used to replace a WebView whose renderer died. */
    private fun buildWebView(): WebView = WebView(this).apply {
        settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
        }
        isVerticalScrollBarEnabled = false
        isHorizontalScrollBarEnabled = false
        webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val url = request?.url?.toString() ?: return false
                if (SessionTarget.sameOrigin(url, sessionOrigin)) {
                    return false
                }
                startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
                return true
            }

            override fun onPageCommitVisible(view: WebView?, url: String?) = loader.finish()

            override fun onReceivedError(view: WebView?, request: WebResourceRequest?, error: WebResourceError?) {
                if (request?.isForMainFrame == true) loader.fail()
            }

            // A reload or rebuild starts a fresh page that doesn't know the
            // session is muted.
            override fun onPageFinished(view: WebView?, url: String?) {
                loader.finish()
                if (SessionHub.muted) applyMute(true)
            }

            override fun onRenderProcessGone(view: WebView?, detail: RenderProcessGoneDetail?): Boolean {
                Diagnostics.log("renderer gone (crashed=${detail?.didCrash()}) — rebuilding the WebView")
                root.removeView(webView)
                webView.destroy()
                webView = buildWebView()
                root.addView(webView, 0, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
                loader.begin()
                webView.loadUrl(sessionUrl)
                return true
            }
        }
        webChromeClient = object : WebChromeClient() {
            override fun onProgressChanged(view: WebView?, newProgress: Int) = loader.onProgress(newProgress)

            override fun onPermissionRequest(request: PermissionRequest?) {
                if (request == null) return
                if (SessionTarget.sameOrigin(request.origin.toString(), sessionOrigin)) {
                    request.grant(request.resources)
                } else {
                    request.deny()
                }
            }
        }
        // Piece 2 installs the bridge with native capture off, so getUserMedia
        // still reaches the WebView's own microphone. Piece 4 turns it on.
        PageBridge(this@SessionActivity, sessionOrigin, ::onPageMessage).install(this, nativeMicEnabled = false)

        // R? (real-phone bug): PaneSwipe's horizontal
        // scroll-snap track can span the full screen width, and Android's
        // gesture-navigation back swipe claims a drag that starts anywhere
        // one of its (often OEM-widened — OnePlus's is a known case) edge
        // zones before the page ever sees it, so the pane never moves.
        // Nothing in this app relies on the OS back gesture over the
        // WebView — `onBackPressedDispatcher` above already answers BACK
        // itself — so the whole WebView is excluded from it, kept in sync
        // with its own bounds on every layout pass (rotation, the battery
        // card resizing the frame, a renderer rebuild).
        addOnLayoutChangeListener { v, left, top, right, bottom, _, _, _, _ ->
            v.systemGestureExclusionRects = listOf(Rect(0, 0, right - left, bottom - top))
        }
    }

    /** §6.2: the page's messages, as `SessionViewController.userContentController` handles them. */
    private fun onPageMessage(body: JSONObject) {
        when (body.optString("type")) {
            "micstart" -> Diagnostics.log("page asked for the native microphone " +
                "(${body.optString("mode", "?")}, page context ${body.optInt("sampleRate")} Hz) — native capture is not built yet")
            "micfallback" -> Diagnostics.log("page fell back to WebView capture")
            "fallbackactive" -> Diagnostics.log("the page is on the WebView's microphone")
            "fallbackpending" -> Diagnostics.log("no bridged track to switch — the next microphone request goes to the WebView")
            "fallbackleft" -> Diagnostics.log("the page left the WebView's microphone")
            "fallbackfailed" -> Diagnostics.log("WebView capture refused as well (${body.optString("message", "?")}) — there is no microphone")
            "contextresumed" -> Diagnostics.log("page audio resumed from ${body.optString("from", "?")} " +
                "after ${body.optInt("attempts")} attempt(s)")
            "contextstuck" -> Diagnostics.log("page audio is stuck in ${body.optString("state", "?")} — no microphone and no speaker")
            "contextstate" -> Diagnostics.log("page audio context → ${body.optString("state", "?")}")
            "log" -> Diagnostics.log("page: ${body.optString("message")}")
            "heartbeat" -> onHeartbeat(body)
            else -> if (RescanSignal.isRescanMessage(body.optString("type"))) onNeedsRescan()
        }
    }

    /**
     * The page's own scanner would be a black box here (R4: this app has no
     * `CAMERA` permission), so this hands off to the one that works —
     * clearing the stored pairing first, exactly as a manual rescan would,
     * because the credential that page held belongs to the session being
     * left behind (a fresh token beats a stored credential on the page side
     * regardless — `connect.ts`'s `pairForConnect` — but a stale origin left
     * in [PairingStore] would otherwise reopen this same dead session on
     * the next launch).
     */
    private fun onNeedsRescan() {
        if (rescanHandled) return
        rescanHandled = true
        Diagnostics.log("page needs a rescan — returning to the home page")
        PairingStore.clear(this)
        startActivity(Intent(this, HomeActivity::class.java))
        finish()
    }

    private fun onHeartbeat(body: JSONObject) {
        heartbeats += 1
        val now = SystemClock.elapsedRealtime()
        lastHeartbeatAt = now
        if (pageFrozenReported) {
            pageFrozenReported = false
            Diagnostics.log("page heartbeat resumed after a freeze")
        }
        SessionHub.stalls.heartbeat(now, body.optBoolean("paired", false))?.let(::onStall)
        if (tokenSpend.observe(body.optBoolean("paired", false), now)) {
            PairingStore.spendToken(this)
            Diagnostics.log("token spent — paired for ${TokenSpend.HOLD_MILLIS / 1000}s; future launches open /r")
        }
        if (heartbeats % 15 == 1) {
            Diagnostics.log("page: heartbeat $heartbeats, mic ${body.optString("mode", "?")}, " +
                "${body.optInt("pushed")} frames in, context ${body.optString("contextState", "?")}, " +
                "paired ${body.optBoolean("paired")}, hidden ${body.optBoolean("hidden")}")
            reportNativeSession()
        }
    }

    /**
     * §7.4 case 1, at the first session start: only once the microphone is
     * granted and the service is up, so the card lands on a live session and
     * never on top of the permission dialog.
     */
    private fun askAtSessionStart() {
        val device = batteryCard.device()
        val start = BatteryPolicy.atSessionStart(device, BatteryStore.manufacturerSettled(this))
        if (start.settle) BatteryStore.settleManufacturer(this)
        Diagnostics.log("battery at session start: ${BatteryPolicy.status(device.sdk, device.exempt)}, " +
            "manufacturer ${device.manufacturer} (${if (BatteryPolicy.knownKiller(device.manufacturer) != null) "listed" else "not listed"}), " +
            "request ${if (device.canRequest) "available" else "unavailable"}" +
            if (start.ask != null) " — asking" else " — not asking")
        start.ask?.let(batteryCard::show)
    }

    /** §7.4 case 2: every stall is logged; only one that meets the rule is kept as evidence. */
    private fun onStall(stall: BatteryPolicy.Stall) {
        val exempt = batteryCard.isExempt()
        val evidence = BatteryPolicy.isEvidence(stall, exempt)
        Diagnostics.log("stall: no page heartbeat for ${stall.seconds}s (paired ${stall.paired}, " +
            "screen off ${stall.screenOff}, " +
            "idle ${stall.idle}, silenced ${stall.silenced}, ${if (exempt) "unrestricted" else "optimised"}) — " +
            if (evidence) "kept as battery evidence" else "not battery evidence")
        if (!evidence) return
        BatteryStore.recordStall(this, stall.seconds)
        if (lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) askAfterEvidence()
    }

    /** The evidence card, the next time the app is in front. */
    private fun askAfterEvidence() {
        val pending = BatteryStore.pendingStall(this) ?: return
        val ask = BatteryPolicy.atForeground(batteryCard.device(), pending)
        if (ask == null) {
            Diagnostics.log("battery: dropping ${pending}s stall evidence — nothing left to ask for")
            BatteryStore.clearStall(this)
            return
        }
        batteryCard.show(ask)
    }

    /** Fills `phone_audio_sample`'s native route for Android (§9). */
    private fun reportNativeSession() {
        val audio = getSystemService(AudioManager::class.java)
        val mode = when (audio.mode) {
            AudioManager.MODE_NORMAL -> "normal"
            AudioManager.MODE_IN_COMMUNICATION -> "in_communication"
            AudioManager.MODE_IN_CALL -> "in_call"
            AudioManager.MODE_RINGTONE -> "ringtone"
            else -> "mode_${audio.mode}"
        }
        val route = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val media = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).build()
            audio.getAudioDevicesForAttributes(media).joinToString("+") { "${it.type}:${it.productName}" }
        } else {
            "unknown"
        }
        val info = JSONObject().put("category", "android").put("mode", mode).put("route", route)
        webView.evaluateJavascript(
            "window.__voriAudiotel && window.__voriAudiotel.reportNativeSession($info);", null)
    }

    /**
     * §8's `applyMute`, page half: frames zeroed natively arrive with piece 4.
     * The result comes back from the page itself, so a missing bridge shows.
     */
    override fun applyMute(muted: Boolean) {
        webView.evaluateJavascript(
            "(function () { if (!window.__voriNative) { return 'no bridge'; } " +
                "window.__voriNative.setMuted($muted); return 'delivered'; })();"
        ) { result -> Diagnostics.log("setMuted($muted) → page: ${result.trim('"')}") }
    }

    override fun finishSession() {
        Diagnostics.log("session activity finishing — the WebView closes with it")
        finish()
    }

    /** `transition` is always one of the fixed literals `audiotel.ts` accepts. */
    override fun reportLifecycle(transition: String) {
        if (!::webView.isInitialized) return
        webView.evaluateJavascript(
            "window.__voriAudiotel && window.__voriAudiotel.reportLifecycle('$transition');", null)
    }

    // §7.3 R22: activity visibility. The screen-lock pair comes from the
    // session service's receivers (piece 3). The WebView is deliberately
    // never paused (§7.2).
    override fun onStart() {
        super.onStart()
        Diagnostics.log("← foreground")
        reportLifecycle("native_app_foreground")
        askAfterEvidence()
    }

    override fun onStop() {
        super.onStop()
        Diagnostics.log("→ background")
        reportLifecycle("native_app_background")
    }

    override fun onDestroy() {
        main.removeCallbacks(livenessCheck)
        if (SessionHub.page === this) SessionHub.page = null
        // The service is not stopped from here. Swipe-away destroys this
        // activity first; stopping the service now would drop the process out
        // of the foreground and the system would kill it before
        // `onTaskRemoved` runs. The service ends the session itself.
        if (::webView.isInitialized) {
            (webView.parent as? ViewGroup)?.removeView(webView)
            webView.destroy()
        }
        super.onDestroy()
    }

    companion object {
        private const val PAGE_FREEZE_MILLIS = 6_000L
    }
}
