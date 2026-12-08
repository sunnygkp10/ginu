package ai.ginu.android

import android.animation.ObjectAnimator
import android.content.Context
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.animation.AccelerateDecelerateInterpolator
import android.widget.Button
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.graphics.Color
import android.widget.ProgressBar
import android.widget.TextView
import androidx.core.content.ContextCompat

/**
 * What a WebView shows between "started loading" and "first paint": the Ginu
 * mark, pulsing, over the app's dark ground, with a thin progress bar. If the
 * load fails it becomes one line and a Retry button, never a blank screen.
 * Shared by About and the paired session; vori-ios has the same thing as
 * `PageLoaderView` — change them together.
 *
 * [warm] (About) covers the whole screen with the home carousel's backdrop — the photo melting
 * into a flat copper accent — and sits the Ginu face low on the accent with a spinner just under
 * it, instead of the dark ground and lockup. Matches vori-ios `PageLoaderView(warm:)`.
 *
 * Add it above the WebView in a FrameLayout, then: [begin] when a load starts,
 * [onProgress] from `WebChromeClient.onProgressChanged`, [finish] when the page
 * has painted (`onPageCommitVisible`, with `onPageFinished` as the backstop),
 * [fail] on a main-frame error. [onRetry] reloads.
 */
class PageLoader(context: Context, private val warm: Boolean = false) : FrameLayout(context) {

    var onRetry: () -> Unit = {}

    private val mark = ImageView(context)
    private val spinner = ProgressBar(context)
    private val bar = ProgressBar(context, null, android.R.attr.progressBarStyleHorizontal)
    private val message = TextView(context)
    private val retry = Button(context)
    private val column = LinearLayout(context)
    private var pulse: ObjectAnimator? = null

    /** "Remove animations" (animator duration scale 0) is Android's Reduce Motion. */
    private val reduceMotion: Boolean
        get() = Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f

    init {
        val cream = ContextCompat.getColor(context, R.color.ginu_cream)
        isClickable = true // swallow touches meant for the page beneath

        if (warm) {
            addView(WarmBackdrop(context), LayoutParams(MATCH_PARENT, MATCH_PARENT))
            mark.setImageResource(R.drawable.ginu_mark)
            mark.adjustViewBounds = true
            mark.importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_NO
            spinner.isIndeterminate = true
            spinner.indeterminateTintList = android.content.res.ColorStateList.valueOf(Color.WHITE)
            spinner.contentDescription = "Loading"
            // Low on the screen (74%), below where the photo has finished fading into the accent.
            column.orientation = LinearLayout.VERTICAL
            column.gravity = Gravity.CENTER_HORIZONTAL
            column.addView(mark, LinearLayout.LayoutParams(dp(140), WRAP_CONTENT))
            column.addView(spinner, LinearLayout.LayoutParams(dp(36), dp(36)).apply { topMargin = dp(28) })
            addView(column, LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        } else {
            setBackgroundColor(ContextCompat.getColor(context, R.color.ginu_glow_edge))
            mark.setImageResource(R.drawable.ginu_lockup)
            mark.contentDescription = "Ginu"
            addView(mark, LayoutParams(dp(220), WRAP_CONTENT, Gravity.CENTER))
        }

        bar.max = 100
        bar.progressTintList = android.content.res.ColorStateList.valueOf(cream)
        bar.progressBackgroundTintList = android.content.res.ColorStateList.valueOf(0)
        addView(bar, LayoutParams(MATCH_PARENT, dp(2), Gravity.TOP))

        message.text = "Couldn't load the website"
        message.textSize = 17f
        message.setTextColor(ContextCompat.getColor(context, if (warm) R.color.ginu_cream else R.color.ginu_cream_muted))
        message.gravity = Gravity.CENTER
        message.visibility = GONE
        addView(message, LayoutParams(MATCH_PARENT, WRAP_CONTENT, Gravity.CENTER).apply {
            setMargins(dp(32), 0, dp(32), dp(56))
        })

        retry.text = "Retry"
        retry.isAllCaps = false
        retry.textSize = 17f
        retry.stateListAnimator = null
        retry.setTextColor(cream)
        retry.background = ContextCompat.getDrawable(context, R.drawable.bg_button_secondary)
        retry.visibility = GONE
        retry.setOnClickListener { onRetry() }
        addView(retry, LayoutParams(dp(160), dp(52), Gravity.CENTER).apply { topMargin = dp(40) })
    }

    /** Show the loader — call when a load starts (or restarts). */
    fun begin() {
        animate().cancel()
        alpha = 1f
        visibility = VISIBLE
        message.visibility = GONE
        retry.visibility = GONE
        mark.visibility = VISIBLE
        if (warm) spinner.visibility = VISIBLE
        bar.visibility = VISIBLE
        bar.progress = 0
        startPulse()
    }

    fun onProgress(percent: Int) {
        if (retry.visibility == VISIBLE) return
        bar.progress = percent
    }

    /** The page has painted: fade out quickly (instantly under Reduce Motion). */
    fun finish() {
        if (visibility != VISIBLE || retry.visibility == VISIBLE) return
        stopPulse()
        if (reduceMotion) {
            visibility = GONE
            return
        }
        animate().alpha(0f).setDuration(200).withEndAction {
            visibility = GONE
            alpha = 1f
        }.start()
    }

    /** The load failed: one line and Retry in place of the mark. */
    fun fail() {
        animate().cancel()
        alpha = 1f
        visibility = VISIBLE
        stopPulse()
        mark.visibility = GONE
        spinner.visibility = GONE
        bar.visibility = GONE
        message.visibility = VISIBLE
        retry.visibility = VISIBLE
    }

    private fun startPulse() {
        stopPulse()
        if (reduceMotion) return
        pulse = ObjectAnimator.ofFloat(mark, View.ALPHA, 1f, if (warm) 0.8f else 0.45f).apply {
            duration = 1100
            repeatMode = ObjectAnimator.REVERSE
            repeatCount = ObjectAnimator.INFINITE
            interpolator = AccelerateDecelerateInterpolator()
            start()
        }
    }

    private fun stopPulse() {
        pulse?.cancel()
        pulse = null
        mark.alpha = 1f
    }

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        if (!warm) return
        // The face's centre sits at 74% of the height.
        val markHeight = dp(140) * 225 / 672
        (column.layoutParams as LayoutParams).topMargin = (h * 0.74f).toInt() - markHeight / 2
        column.requestLayout()
    }

    override fun onDetachedFromWindow() {
        stopPulse()
        super.onDetachedFromWindow()
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()
}
