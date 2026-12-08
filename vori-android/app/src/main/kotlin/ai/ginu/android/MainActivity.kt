package ai.ginu.android

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val pairing = PairingStore.read(this)
        // A debug `vori.pair` extra is a fresh pairing and outranks the stored one.
        val intent = if (pairing != null && !this.intent.hasExtra("vori.pair")) {
            Intent(this, SessionActivity::class.java).apply {
                data = android.net.Uri.parse(pairing.sessionUrl)
            }
        } else if (this.intent.hasExtra("vori.pair")) {
            Intent(this, PairingActivity::class.java).apply {
                putExtras(this@MainActivity.intent)
            }
        } else {
            // Unpaired: the home page, not the scanner. Connect goes on from there.
            Intent(this, HomeActivity::class.java)
        }
        startActivity(intent)
        finish()
    }
}
