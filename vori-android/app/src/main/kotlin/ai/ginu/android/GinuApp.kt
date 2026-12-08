package ai.ginu.android

import android.app.Application
import android.os.Build
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature

class GinuApp : Application() {
    override fun onCreate() {
        super.onCreate()
        Diagnostics.init(this)
        Diagnostics.log("Ginu ${BuildConfig.VERSION_NAME} starting on Android ${Build.VERSION.RELEASE} " +
            "(API ${Build.VERSION.SDK_INT}, ${Build.MANUFACTURER} ${Build.MODEL})")
        // §9 and A4: the two features the page bridge cannot work without.
        val webView = WebViewCompat.getCurrentWebViewPackage(this)
        Diagnostics.log("webview ${webView?.packageName ?: "?"} ${webView?.versionName ?: "?"}; " +
            "DOCUMENT_START_SCRIPT=${WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)} " +
            "WEB_MESSAGE_LISTENER=${WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)} " +
            "MULTI_PROCESS=${WebViewFeature.isFeatureSupported(WebViewFeature.MULTI_PROCESS)}")
    }
}
