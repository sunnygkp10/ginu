package ai.ginu.android

import com.google.android.gms.common.ConnectionResult
import com.google.mlkit.common.MlKitException
import org.junit.Assert.*
import org.junit.Test

/** R2: every state but Ready still explains itself and leaves typing as the way in. */
class ScanGateTest {
    @Test
    fun playServicesPresentIsReadyAndSilent() {
        val gate = ScanGate.fromPlayServices(ConnectionResult.SUCCESS)
        assertSame(ScanGate.Ready, gate)
        assertTrue(gate.canScan)
        assertNull(gate.note)
    }

    @Test
    fun noPlayServicesTurnsTheButtonOffAndSaysWhy() {
        for (status in listOf(
            ConnectionResult.SERVICE_MISSING,
            ConnectionResult.SERVICE_DISABLED,
            ConnectionResult.SERVICE_INVALID,
            ConnectionResult.SERVICE_MISSING_PERMISSION,
        )) {
            val gate = ScanGate.fromPlayServices(status)
            assertSame("status $status", ScanGate.NoPlayServices, gate)
            assertFalse(gate.canScan)
            assertTrue(gate.note!!.contains("Paste the link"))
        }
    }

    @Test
    fun anOutOfDatePlayServicesSaysUpdate() {
        val gate = ScanGate.fromPlayServices(ConnectionResult.SERVICE_VERSION_UPDATE_REQUIRED)
        assertSame(ScanGate.PlayServicesNeedsUpdate, gate)
        assertFalse(gate.canScan)
        assertTrue(gate.note!!.contains("paste the link"))
    }

    @Test
    fun aMissingScannerModuleIsDownloadingAndRetryable() {
        // Code 200 with this message is what the ginu35 emulator actually returned.
        for (code in listOf(MlKitException.CODE_SCANNER_UNAVAILABLE, MlKitException.UNAVAILABLE)) {
            val gate = ScanGate.fromScanError(code, "Waiting for the Barcode UI module to be downloaded.")
            assertSame("code $code", ScanGate.Downloading, gate)
            assertTrue(gate.canScan)
            assertTrue(gate.note!!.contains("paste the link"))
        }
    }

    @Test
    fun theScannerSayingPlayServicesIsTooOldTurnsTheButtonOff() {
        val gate = ScanGate.fromScanError(MlKitException.CODE_SCANNER_GOOGLE_PLAY_SERVICES_VERSION_TOO_OLD, "")
        assertSame(ScanGate.PlayServicesNeedsUpdate, gate)
        assertFalse(gate.canScan)
    }

    @Test
    fun aRefusedCameraSaysWhereToChangeIt() {
        val gate = ScanGate.fromScanError(MlKitException.CODE_SCANNER_CAMERA_PERMISSION_NOT_GRANTED, "")
        assertSame(ScanGate.CameraRefused, gate)
        assertTrue(gate.note!!.contains("Google Play services"))
    }

    @Test
    fun aCancelOrADoubleTapIsNotAnError() {
        assertSame(ScanGate.Ready, ScanGate.fromScanError(MlKitException.CODE_SCANNER_CANCELLED, ""))
        assertSame(ScanGate.Ready, ScanGate.fromScanError(MlKitException.CODE_SCANNER_TASK_IN_PROGRESS, ""))
    }

    @Test
    fun anyOtherFailureNamesItselfAndPointsAtTyping() {
        val gate = ScanGate.fromScanError(MlKitException.INTERNAL, "camera busy")
        assertTrue(gate is ScanGate.Failed)
        assertTrue(gate.note!!.contains("camera busy"))
        assertTrue(gate.note!!.contains("Paste the link"))
    }

    @Test
    fun aFailureThatIsNotMlKitsIsNotMistakenForADownload() {
        assertTrue(ScanGate.fromScanError(null, "") is ScanGate.Failed)
    }
}
