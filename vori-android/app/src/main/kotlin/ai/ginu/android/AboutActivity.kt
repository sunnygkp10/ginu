package ai.ginu.android

import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat

/**
 * The project's site, inside the app, with a Back control above it. Every
 * link stays in this WebView (a [WebViewClient] that doesn't override URL
 * loading) — nothing is handed to Chrome. Back, the control or the system
 * gesture, closes it and lands on [HomeActivity], which is still underneath.
 */
class AboutActivity : ComponentActivity() {

    private lateinit var webView: WebView
    private lateinit var loader: PageLoader

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val ink = ContextCompat.getColor(this, R.color.ginu_ink)
        val cream = ContextCompat.getColor(this, R.color.ginu_cream)
        // The loader runs edge to edge under the status bar, as on iOS.
        WindowCompat.setDecorFitsSystemWindows(window, false)
        window.statusBarColor = Color.TRANSPARENT
        window.navigationBarColor = Color.TRANSPARENT
        WindowCompat.getInsetsController(window, window.decorView).isAppearanceLightStatusBars = false

        val back = TextView(this).apply {
            text = "‹ Back"
            textSize = 17f
            setTextColor(cream)
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(16), 0, dp(16), 0)
            contentDescription = "Back to home"
            setShadowLayer(8f * resources.displayMetrics.density, 0f, 0f, Color.argb(160, 0, 0, 0))
            setOnClickListener { finish() }
        }

        webView = WebView(this).apply {
            setBackgroundColor(ink)
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            webViewClient = object : WebViewClient() {
                override fun onPageStarted(view: WebView?, url: String?, favicon: Bitmap?) = loader.begin()
                override fun onPageCommitVisible(view: WebView?, url: String?) = loader.finish()
                override fun onPageFinished(view: WebView?, url: String?) = loader.finish()
                override fun onReceivedError(view: WebView?, request: WebResourceRequest?, error: WebResourceError?) {
                    if (request?.isForMainFrame == true) loader.fail()
                }
            }
            webChromeClient = object : WebChromeClient() {
                override fun onProgressChanged(view: WebView?, newProgress: Int) = loader.onProgress(newProgress)
            }
        }
        loader = PageLoader(this, warm = true).apply { onRetry = { begin(); webView.loadUrl(ABOUT_URL) } }

        // The page sits below Back; the loader covers the whole screen and Back is raised above it.
        val root = FrameLayout(this).apply {
            setBackgroundColor(ContextCompat.getColor(this@AboutActivity, R.color.ginu_glow_edge))
            addView(webView, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
            addView(loader, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
            addView(back, FrameLayout.LayoutParams(WRAP_CONTENT, dp(44)))
        }
        ViewCompat.setOnApplyWindowInsetsListener(root) { _, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            (webView.layoutParams as FrameLayout.LayoutParams).setMargins(bars.left, bars.top + dp(44), bars.right, bars.bottom)
            (back.layoutParams as FrameLayout.LayoutParams).setMargins(bars.left, bars.top, 0, 0)
            root.requestLayout()
            WindowInsetsCompat.CONSUMED
        }
        setContentView(root)

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() = finish()
        })

        loader.begin()
        if (savedInstanceState == null) webView.loadUrl(ABOUT_URL) else webView.restoreState(savedInstanceState)
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        webView.saveState(outState)
    }

    override fun onDestroy() {
        webView.destroy()
        super.onDestroy()
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    companion object {
        /** The one place the About address lives. When the site moves from the
         *  beta host to ginu.ai, change this line and nothing else. */
        const val ABOUT_URL = "https://ginu.ai"
    }
}
