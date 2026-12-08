package ai.ginu.android

import com.google.android.gms.common.ConnectionResult
import com.google.mlkit.common.MlKitException

/**
 * What the pairing screen's *Scan code* button can honestly offer (§4, R2).
 *
 * The scanner is Google's code scanner, which runs inside Play services rather
 * than in Ginu — that is why it needs no `CAMERA` permission (R4). It also
 * means it only exists where Play services does, and its UI module is
 * downloaded by Play services on first need. Every state but [Ready] leaves
 * typing as the way in, and says why.
 */
sealed class ScanGate(val canScan: Boolean, val note: String?) {
    object Ready : ScanGate(true, null)

    /** No usable Play services: the button stays off and says so. */
    object NoPlayServices : ScanGate(
        false,
        "Scanning needs Google Play services, which isn't available on this phone. Paste the link instead."
    )

    object PlayServicesNeedsUpdate : ScanGate(
        false,
        "Scanning needs a newer Google Play services. Update it from the Play Store, or paste the link."
    )

    /** The scanner module isn't on the phone yet; Play services fetches it. Trying again is the fix. */
    object Downloading : ScanGate(
        true,
        "Google Play services is still downloading the scanner, which needs a connection. " +
            "Try again in a minute, or paste the link."
    )

    /** The camera prompt belongs to Play services, not Ginu (R4), so a no is changed there. */
    object CameraRefused : ScanGate(
        true,
        "Google Play services wasn't allowed to use the camera. Allow it and scan again, or paste the link."
    )

    /** The scanner launched and failed for a reason Ginu can't repair. */
    class Failed(detail: String) : ScanGate(
        true,
        "The scanner didn't open ($detail). Paste the link instead."
    )

    companion object {
        /** From `GoogleApiAvailability.isGooglePlayServicesAvailable`. */
        fun fromPlayServices(status: Int): ScanGate = when (status) {
            ConnectionResult.SUCCESS -> Ready
            ConnectionResult.SERVICE_VERSION_UPDATE_REQUIRED,
            ConnectionResult.SERVICE_UPDATING -> PlayServicesNeedsUpdate
            else -> NoPlayServices
        }

        /** From the failure listener of `GmsBarcodeScanner.startScan`. */
        fun fromScanFailure(e: Exception): ScanGate =
            fromScanError((e as? MlKitException)?.errorCode, e.message ?: e.javaClass.simpleName)

        /** Split out because an `MlKitException` can't be built off-device. */
        fun fromScanError(mlKitCode: Int?, detail: String): ScanGate = when (mlKitCode) {
            // 200 is what a first tap on a fresh sideloaded install really
            // returns, with "Waiting for the Barcode UI module to be
            // downloaded." (emulator).
            MlKitException.CODE_SCANNER_UNAVAILABLE, MlKitException.UNAVAILABLE -> Downloading
            MlKitException.CODE_SCANNER_GOOGLE_PLAY_SERVICES_VERSION_TOO_OLD -> PlayServicesNeedsUpdate
            MlKitException.CODE_SCANNER_CAMERA_PERMISSION_NOT_GRANTED -> CameraRefused
            // A second tap while one scan is open, or the scanner's own back: nothing went wrong.
            MlKitException.CODE_SCANNER_TASK_IN_PROGRESS, MlKitException.CODE_SCANNER_CANCELLED -> Ready
            else -> Failed(detail.ifBlank { "no reason given" })
        }
    }
}
