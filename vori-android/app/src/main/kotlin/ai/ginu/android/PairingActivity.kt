package ai.ginu.android

import android.content.ClipboardManager
import android.content.Intent
import android.graphics.Typeface
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import com.google.android.gms.common.GoogleApiAvailability
import com.google.mlkit.common.MlKitException
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning

/**
 * Pairing, once (R1–R4, §4).
 *
 * Two ways in, equal: *Scan code* hands the Mac's QR to Google's code scanner,
 * and *Paste the link instead* reads the same link from the clipboard (or opens a field to fix it by hand). Both end in
 * [accept], which gives the raw text to [PairingParser.parse] — there is no
 * second notion of what a pairing link is. The scanner runs in Play services,
 * so Ginu never asks for the camera (R4); where it can't run, the button says
 * why and the field is still there (R2).
 *
 * Styled to match vori-ios (the real Ginu mark, its dark theme, its type and
 * colours) rather than default Material — the platform differs (iOS scans
 * live in this screen; Android's scanner is Play services' own full-screen
 * overlay, launched by the button below), but the screen someone lands on
 * between sessions should still read as the same product.
 */
class PairingActivity : ComponentActivity() {
    private lateinit var scanButton: Button
    private lateinit var scanNote: TextView
    private lateinit var pasteButton: Button
    private lateinit var urlInput: EditText
    private val manualEntry by lazy { LinearLayout(this) }
    private lateinit var status: TextView
    private var handled = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        window.statusBarColor = android.graphics.Color.TRANSPARENT
        window.navigationBarColor = android.graphics.Color.TRANSPARENT

        val ink = ContextCompat.getColor(this, R.color.ginu_ink)
        val cream = ContextCompat.getColor(this, R.color.ginu_cream)
        // Full cream (~17:1 on the launch ground) for every line.
        val creamMuted = cream
        val creamFaint = cream
        val back = TextView(this).apply {
            text = "‹ Back"
            textSize = 17f
            setTextColor(cream)
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(16), 0, dp(16), 0)
            contentDescription = "Back to home"
            setOnClickListener { finish() }
        }

        val column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(16), dp(24), dp(24))
        }

        // The drawn lockup: the face mark and the "Ginu" wordmark as one image.
        column.addView(ImageView(this).apply {
            setImageResource(R.drawable.ginu_lockup)
            contentDescription = "Ginu"
            adjustViewBounds = true
        }, LinearLayout.LayoutParams(dp(220), WRAP_CONTENT).apply {
            gravity = Gravity.CENTER_HORIZONTAL
            bottomMargin = dp(4)
        })


        column.addView(TextView(this).apply {
            text = "Pair with your computer"
            textSize = 22f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(cream)
        })
        column.addView(TextView(this).apply {
            text = "Scan the code on your computer's remote connection screen. If the scanner won't read it, " +
                "paste the pairing link instead."
            textSize = 15f
            setTextColor(creamMuted)
            setPadding(0, dp(8), 0, dp(20))
        })

        scanButton = Button(this).apply {
            text = "Scan code"
            isAllCaps = false
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(ink)
            background = ContextCompat.getDrawable(this@PairingActivity, R.drawable.bg_button_primary)
            setOnClickListener { startScan() }
        }
        column.addView(scanButton, LinearLayout.LayoutParams(MATCH_PARENT, dp(52)))

        scanNote = TextView(this).apply {
            textSize = 14f
            setTextColor(creamMuted)
            setPadding(0, dp(10), 0, 0)
            visibility = View.GONE
        }
        column.addView(scanNote)

        pasteButton = Button(this).apply {
            text = "Paste the link instead"
            isAllCaps = false
            setTextColor(cream)
            textSize = 15f
            setCompoundDrawablesRelativeWithIntrinsicBounds(R.drawable.ic_paste, 0, 0, 0)
            compoundDrawablePadding = dp(8)
            background = ContextCompat.getDrawable(this@PairingActivity, R.drawable.bg_button_secondary)
            setOnClickListener { pasteTapped() }
        }
        column.addView(pasteButton, LinearLayout.LayoutParams(MATCH_PARENT, dp(48)).apply { topMargin = dp(16) })

        urlInput = EditText(this).apply {
            hint = "https://remote.ginu.ai/r/…"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            imeOptions = EditorInfo.IME_ACTION_GO
            isSingleLine = true
            textSize = 15f
            setTextColor(cream)
            setHintTextColor(creamMuted)
            background = ContextCompat.getDrawable(this@PairingActivity, R.drawable.bg_field)
            setPadding(dp(12), dp(10), dp(12), dp(10))
            // A hardware Enter arrives twice, once per key edge; act on the down edge only.
            setOnEditorActionListener { _, actionId, event ->
                if (actionId != EditorInfo.IME_ACTION_GO && event?.keyCode != KeyEvent.KEYCODE_ENTER) {
                    false
                } else {
                    if (event == null || event.action == KeyEvent.ACTION_DOWN) connectTyped()
                    true
                }
            }
        }
        // Hidden until the clipboard didn't hold a good link, or scanning can't run.
        manualEntry.orientation = LinearLayout.VERTICAL
        manualEntry.visibility = View.GONE
        manualEntry.addView(urlInput, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(12) })
        manualEntry.addView(Button(this).apply {
            text = "Pair this phone"
            isAllCaps = false
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(ink)
            background = ContextCompat.getDrawable(this@PairingActivity, R.drawable.bg_button_primary)
            setOnClickListener { connectTyped() }
        }, LinearLayout.LayoutParams(MATCH_PARENT, dp(52)).apply { topMargin = dp(12) })
        column.addView(manualEntry)

        column.addView(TextView(this).apply {
            text = "Scanning needs no camera permission: Google Play services reads the code " +
                "and gives Ginu only the link."
            textSize = 13f
            setTextColor(creamFaint)
            setPadding(0, dp(16), 0, 0)
        })

        status = TextView(this).apply {
            textSize = 14f
            setTextColor(ContextCompat.getColor(this@PairingActivity, R.color.ginu_error))
            setPadding(0, dp(16), 0, 0)
        }
        column.addView(status)

        // The copper ground behind a scroller, with Back floating above it, as on iOS.
        val scroller = ScrollView(this).apply { addView(column) }
        val root = FrameLayout(this).apply {
            addView(CopperGroundView(this@PairingActivity), FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
            addView(scroller, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
            addView(back, FrameLayout.LayoutParams(WRAP_CONTENT, dp(44)))
        }
        ViewCompat.setOnApplyWindowInsetsListener(root) { _, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            scroller.setPadding(bars.left, bars.top + dp(44), bars.right, bars.bottom)
            (back.layoutParams as FrameLayout.LayoutParams).setMargins(bars.left, bars.top, 0, 0)
            root.requestLayout()
            WindowInsetsCompat.CONSUMED
        }
        setContentView(root)

        showGate(ScanGate.fromPlayServices(
            GoogleApiAvailability.getInstance().isGooglePlayServicesAvailable(this)
        ))

        if (BuildConfig.DEBUG) {
            intent.getStringExtra("vori.pair")?.let { accept(it, "extra") }
        }
        // From the home page's Connect: go straight to the scanner, as iOS
        // does. Cancelling it leaves this screen (pasted link, Back to home).
        if (savedInstanceState == null && intent.getBooleanExtra(EXTRA_AUTOSCAN, false) && scanButton.isEnabled) {
            startScan()
        }
    }

    private fun showGate(gate: ScanGate) {
        Diagnostics.log("scan gate: ${gate.javaClass.simpleName}")
        scanButton.isEnabled = gate.canScan
        scanButton.alpha = if (gate.canScan) 1f else 0.5f
        scanNote.text = gate.note
        scanNote.visibility = if (gate.note == null) View.GONE else View.VISIBLE
        if (!gate.canScan) showManualEntry()
    }

    private fun startScan() {
        status.text = ""
        val options = GmsBarcodeScannerOptions.Builder()
            .setBarcodeFormats(Barcode.FORMAT_QR_CODE)
            .build()
        Diagnostics.log("scan: starting")
        GmsBarcodeScanning.getClient(this, options).startScan()
            .addOnSuccessListener { barcode ->
                showGate(ScanGate.Ready)
                accept(barcode.rawValue ?: "", "scan")
            }
            .addOnCanceledListener { Diagnostics.log("scan: cancelled") }
            .addOnFailureListener { e ->
                Diagnostics.log("scan: failed (code ${(e as? MlKitException)?.errorCode}): $e")
                showGate(ScanGate.fromScanFailure(e))
            }
    }

    /** Reads the link from the clipboard. A good link pairs at once; anything else opens the field
     *  with what was copied, so it can be fixed by hand. */
    private fun pasteTapped() {
        val clip = getSystemService(ClipboardManager::class.java).primaryClip
        val copied = (if (clip != null && clip.itemCount > 0) clip.getItemAt(0).coerceToText(this)?.toString() else null)
            ?.trim().orEmpty()
        if (PairingParser.parse(copied) != null) {
            accept(copied, "pasted")
            return
        }
        showManualEntry()
        urlInput.setText(copied)
        urlInput.setSelection(urlInput.text.length)
        status.text = if (copied.isEmpty()) {
            "The clipboard is empty. Copy the link on your computer, then paste it here."
        } else {
            "That is not a Ginu pairing link. Try the code on your computer's screen."
        }
    }

    private fun showManualEntry() {
        manualEntry.visibility = View.VISIBLE
        urlInput.requestFocus()
    }

    private fun connectTyped() {
        val raw = urlInput.text.toString()
        if (raw.isBlank()) return
        accept(raw, "typed")
    }

    private fun accept(raw: String, source: String) {
        if (handled) return
        val pairing = PairingParser.parse(raw)
        if (pairing == null) {
            // The raw text is not logged: a foreign code can hold a Wi-Fi password.
            Diagnostics.log("pairing: refused a $source link (${raw.length} chars)")
            status.text = "That is not a Ginu pairing link. Try the code on your computer's screen."
            return
        }
        handled = true
        Diagnostics.log("pairing: from $source, origin ${pairing.origin}")
        PairingStore.save(this, pairing)

        // Tells the home page underneath that its job is done.
        setResult(RESULT_OK)
        startActivity(Intent(this, SessionActivity::class.java).apply {
            data = android.net.Uri.parse(pairing.sessionUrl)
        })
        finish()
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    companion object {
        const val EXTRA_AUTOSCAN = "vori.autoscan"
    }
}
