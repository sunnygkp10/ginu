package ai.ginu.android

import android.content.ActivityNotFoundException
import android.content.Intent
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat

/**
 * The R21 card (§7.4): one line of reason over the bottom of the session
 * screen, *Allow* to open Android's exemption dialog, *Not now* to drop it.
 * It never covers the page modally, so a session carries on under it.
 *
 * Built in [ComponentActivity.onCreate], because the result launcher must be
 * registered before the activity starts.
 */
class BatteryCard(private val activity: ComponentActivity, parent: FrameLayout) {
    private var showing: BatteryPolicy.Ask? = null

    private val message = TextView(activity).apply {
        textSize = 14f
        setTextColor(0xFFFFFFFF.toInt())
    }

    private val view: LinearLayout = LinearLayout(activity).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(16), dp(14), dp(16), dp(8))
        background = GradientDrawable().apply {
            setColor(0xF2202124.toInt())
            cornerRadius = dp(12).toFloat()
        }
        elevation = dp(6).toFloat()
        visibility = View.GONE
        addView(message)
        addView(LinearLayout(activity).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.END
            addView(textButton("Not now") { dismiss() })
            addView(textButton("Allow") { request() })
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
    }

    private val launcher = activity.registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) {
        val exempt = isExempt()
        Diagnostics.log("battery: exemption ${if (exempt) "granted" else "not granted"} — " +
            BatteryPolicy.status(Build.VERSION.SDK_INT, exempt))
    }

    init {
        val margin = dp(12)
        parent.addView(view, FrameLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT, Gravity.BOTTOM).apply {
            setMargins(margin, margin, margin, margin)
        })
        // Edge-to-edge on API 35: keep the card above the navigation bar.
        ViewCompat.setOnApplyWindowInsetsListener(view) { v, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            (v.layoutParams as FrameLayout.LayoutParams).bottomMargin = margin + bars.bottom
            v.requestLayout()
            insets
        }
    }

    /** What the policy needs to know about this phone, read now. */
    fun device(): BatteryPolicy.Device = BatteryPolicy.Device(
        sdk = Build.VERSION.SDK_INT,
        manufacturer = Build.MANUFACTURER,
        exempt = isExempt(),
        canRequest = requestIntent().resolveActivity(activity.packageManager) != null,
    )

    fun isExempt(): Boolean =
        activity.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(activity.packageName)

    fun show(ask: BatteryPolicy.Ask) {
        showing = ask
        message.text = ask.message
        view.visibility = View.VISIBLE
        view.bringToFront()
        Diagnostics.log("battery: card shown (${describe(ask)})")
    }

    val isShowing: Boolean get() = showing != null

    /** A dismissed evidence card doesn't come back until there is new evidence. */
    private fun dismiss() {
        val ask = showing ?: return
        hide()
        if (ask is BatteryPolicy.Ask.Evidence) BatteryStore.clearStall(activity)
        Diagnostics.log("battery: card dismissed (${describe(ask)})")
    }

    private fun request() {
        val ask = showing ?: return
        hide()
        if (ask is BatteryPolicy.Ask.Evidence) BatteryStore.clearStall(activity)
        Diagnostics.log("battery: asking Android for the exemption (${describe(ask)})")
        try {
            launcher.launch(requestIntent())
        } catch (e: ActivityNotFoundException) {
            Diagnostics.log("battery: nothing answers the exemption request: $e")
        }
    }

    private fun hide() {
        showing = null
        view.visibility = View.GONE
    }

    private fun requestIntent() =
        Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${activity.packageName}"))

    private fun describe(ask: BatteryPolicy.Ask): String = when (ask) {
        is BatteryPolicy.Ask.Manufacturer -> "manufacturer ${ask.name}"
        is BatteryPolicy.Ask.Evidence -> "evidence: ${ask.seconds} s stall"
    }

    private fun textButton(label: String, onClick: () -> Unit) =
        Button(activity, null, android.R.attr.borderlessButtonStyle).apply {
            text = label
            setTextColor(0xFF8AB4F8.toInt())
            setTypeface(typeface, Typeface.BOLD)
            setOnClickListener { onClick() }
        }

    private fun dp(value: Int): Int = (value * activity.resources.displayMetrics.density).toInt()
}
