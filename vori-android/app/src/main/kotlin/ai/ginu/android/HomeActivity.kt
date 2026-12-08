package ai.ginu.android

import android.content.Intent
import android.graphics.Color
import android.os.Bundle
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat

/**
 * Where an unpaired phone lands: a slow photo carousel across the top, then
 * the face mark, one line, and two ways on. The Android build of the
 * approved carousel home (the iOS build is separate; the copy and the order
 * are shared, the rest is each platform's own).
 *
 * *Pair this phone* opens [PairingActivity] (and starts its scanner at once);
 * backing out of it returns here because this activity stays underneath.
 * *About Ginu* opens [AboutActivity] the same way. A completed pairing
 * finishes this activity too, so the session is the only thing left.
 *
 * The carousel and its layout are in HomeCarousel.kt; its rules (timing,
 * remove-animations, TalkBack) are in [CarouselPolicy].
 */
class HomeActivity : ComponentActivity() {

    private lateinit var root: HomeRoot

    private val pairing = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        if (result.resultCode == RESULT_OK) finish()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // The photo runs under the status bar; the system bars go transparent.
        WindowCompat.setDecorFitsSystemWindows(window, false)
        window.statusBarColor = Color.TRANSPARENT
        window.navigationBarColor = Color.TRANSPARENT
        WindowCompat.getInsetsController(window, window.decorView).isAppearanceLightStatusBars = false

        val block = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(dp(20), 0, dp(20), dp(46))
        }
        block.addView(ImageView(this).apply {
            setImageResource(R.drawable.ginu_mark)
            contentDescription = getString(R.string.home_mark_description)
            adjustViewBounds = true
        }, LinearLayout.LayoutParams(dp(112), WRAP_CONTENT))

        block.addView(TextView(this).apply {
            setText(R.string.home_lede)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 15.5f)
            setLineSpacing(0f, 1.2f)
            setTextColor(Color.parseColor("#A9B1AC"))
            gravity = Gravity.CENTER_HORIZONTAL
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply {
            topMargin = dp(12)
            marginStart = dp(24); marginEnd = dp(24)
            bottomMargin = dp(40)
        })

        block.addView(pill(R.drawable.ic_scan, R.string.home_pair) {
            pairing.launch(Intent(this, PairingActivity::class.java).putExtra(PairingActivity.EXTRA_AUTOSCAN, true))
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        block.addView(aboutRow {
            startActivity(Intent(this, AboutActivity::class.java))
        }, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { topMargin = dp(6) })

        root = HomeRoot(this, homeSlides, block)
        ViewCompat.setOnApplyWindowInsetsListener(root) { _, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            // The 46dp below About already clears a gesture bar; add only what a button bar needs on top.
            block.setPadding(dp(20), 0, dp(20), dp(46) + maxOf(0, bars.bottom - dp(24)))
            WindowInsetsCompat.CONSUMED
        }
        setContentView(root)
    }

    override fun onStart() { super.onStart(); root.start() }

    override fun onStop() { root.stop(); super.onStop() }

    /** The cream primary pill: icon, label, at least 56dp tall and growing with the text size. */
    private fun pill(icon: Int, label: Int, onClick: () -> Unit) = LinearLayout(this).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER
        minimumHeight = dp(56)
        setPadding(dp(20), dp(8), dp(20), dp(8))
        setBackgroundResource(R.drawable.bg_pair_pill)
        isClickable = true
        isFocusable = true
        addView(ImageView(context).apply {
            setImageResource(icon)
            importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
        }, LinearLayout.LayoutParams(dp(20), dp(20)).apply { marginEnd = dp(10) })
        addView(TextView(context).apply {
            setText(label)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 17f)
            typeface = android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL)
            setTextColor(Color.parseColor("#0B0D0B"))
        })
        setOnClickListener { onClick() }
        ViewCompat.setAccessibilityDelegate(this, buttonRole())
    }

    private fun aboutRow(onClick: () -> Unit) = LinearLayout(this).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER
        minimumHeight = dp(48)
        minimumWidth = dp(48)
        setPadding(dp(16), 0, dp(16), 0)
        isClickable = true
        isFocusable = true
        val ripple = android.util.TypedValue()
        context.theme.resolveAttribute(android.R.attr.selectableItemBackground, ripple, true)
        setBackgroundResource(ripple.resourceId)
        addView(ImageView(context).apply {
            setImageResource(R.drawable.ic_info)
            importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
        }, LinearLayout.LayoutParams(dp(18), dp(18)).apply { marginEnd = dp(6) })
        addView(TextView(context).apply {
            setText(R.string.home_about)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 16f)
            typeface = android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL)
            setTextColor(Color.parseColor("#CFD8D2"))
        })
        setOnClickListener { onClick() }
        ViewCompat.setAccessibilityDelegate(this, buttonRole())
    }

    private fun buttonRole() = object : androidx.core.view.AccessibilityDelegateCompat() {
        override fun onInitializeAccessibilityNodeInfo(host: View, info: androidx.core.view.accessibility.AccessibilityNodeInfoCompat) {
            super.onInitializeAccessibilityNodeInfo(host, info)
            info.className = "android.widget.Button"
        }
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()
}
