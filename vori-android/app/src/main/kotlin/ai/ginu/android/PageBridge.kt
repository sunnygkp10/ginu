package ai.ginu.android

import android.content.Context
import android.net.Uri
import android.webkit.WebView
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.json.JSONObject

/**
 * The injected page script and the message listener (§3.2, §6.2).
 *
 * The script is `NativeMicScript.swift`'s JavaScript, extracted at build time
 * into the `native-mic.js` asset. It talks to the host through
 * `window.webkit.messageHandlers.voriNative.postMessage`, which Android does
 * not have, so a short prelude defines exactly that name and forwards each
 * message, as JSON, to the object androidx.webkit's `addWebMessageListener`
 * exposes. Both are scoped to the paired origin only.
 */
class PageBridge(
    private val context: Context,
    private val origin: String,
    private val onMessage: (JSONObject) -> Unit,
) {
    /** False when this WebView lacks either feature; the page then runs unbridged. */
    fun install(webView: WebView, nativeMicEnabled: Boolean): Boolean {
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER) ||
            !WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)
        ) {
            Diagnostics.log("page bridge NOT installed: this WebView lacks WEB_MESSAGE_LISTENER " +
                "or DOCUMENT_START_SCRIPT — the page will use the WebView's own microphone")
            return false
        }
        val origins = setOf(origin)
        WebViewCompat.addWebMessageListener(webView, LISTENER, origins) { _, message, sourceOrigin, isMainFrame, _ ->
            if (!isMainFrame || sourceOrigin.toString().trimEnd('/') != origin) return@addWebMessageListener
            val body = try {
                JSONObject(message.data ?: return@addWebMessageListener)
            } catch (e: Exception) {
                Diagnostics.log("page bridge: unreadable message from $sourceOrigin")
                return@addWebMessageListener
            }
            onMessage(body)
        }
        WebViewCompat.addDocumentStartJavaScript(webView, PRELUDE + script(nativeMicEnabled), origins)
        Diagnostics.log("page bridge installed for $origin (native microphone ${if (nativeMicEnabled) "on" else "off"})")
        return true
    }

    private fun script(enabled: Boolean): String =
        context.assets.open("native-mic.js").bufferedReader().use { it.readText() }
            .replace("__VORI_NATIVE_MIC_ENABLED__", if (enabled) "true" else "false")

    companion object {
        const val LISTENER = "voriNativeAndroid"

        /** The origin string `addWebMessageListener` and `addDocumentStartJavaScript` accept. */
        fun originOf(uri: Uri): String =
            "${uri.scheme}://${uri.host}" + if (uri.port != -1) ":${uri.port}" else ""

        private val PRELUDE = """
(function () {
  window.__voriNativePlatform = 'android';
  function post(msg) {
    var port = window.$LISTENER;
    if (port) { port.postMessage(JSON.stringify(msg)); }
  }
  // Mute for the WebView's own microphone. The shared script's setMuted
  // only announces 'vori-native-mute'; native frames are zeroed natively,
  // but a track the WebView captured is outside the app's reach, so the
  // page disables it here. The state is kept so a track acquired after the
  // mute starts out disabled.
  var muted = false;
  var tracks = [];
  function applyMute() {
    tracks = tracks.filter(function (t) { return t.readyState !== 'ended'; });
    tracks.forEach(function (t) { t.enabled = !muted; });
  }
  var md = navigator.mediaDevices;
  if (md && typeof md.getUserMedia === 'function') {
    var gum = md.getUserMedia.bind(md);
    md.getUserMedia = function (constraints) {
      return gum(constraints).then(function (s) {
        s.getAudioTracks().forEach(function (t) { tracks.push(t); });
        applyMute();
        return s;
      });
    };
  }
  window.addEventListener('vori-native-mute', function (e) {
    muted = !!(e.detail && e.detail.muted);
    applyMute();
    post({ type: 'log', message: 'mute event received: muted=' + muted + ', ' + tracks.length +
      ' live WebView microphone track(s) ' + (muted ? 'disabled' : 'enabled') });
  }, false);
  if (window.webkit) { return; }
  window.webkit = { messageHandlers: { voriNative: { postMessage: post } } };
})();
""".trimStart()
    }
}
