package io.github.s10ege.voicebridge

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.Build
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.uiautomator.By
import androidx.test.uiautomator.UiDevice
import androidx.test.uiautomator.UiScrollable
import androidx.test.uiautomator.UiSelector
import androidx.test.uiautomator.Until
import java.io.File
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith

/** Real emulator + real tiny.en CPU voicebridge-server; no fake transport or test audio in release. */
@RunWith(AndroidJUnit4::class)
class DictationTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val device = UiDevice.getInstance(instrumentation)
    private val settings = SettingsStore(context)
    private val base = InstrumentationRegistry.getArguments().getString("serverUrl")
        ?: "http://10.0.2.2:8765"
    private val token = InstrumentationRegistry.getArguments().getString("token")
        ?: "emulator-test-only"

    @Test fun settingsSilenceCaptureAndRealWhisperUpload() {
        grant(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= 33) grant(Manifest.permission.POST_NOTIFICATIONS)
        context.startActivity(Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        assertTrue(device.wait(Until.hasObject(By.res(context.packageName, "server_url")), 10_000))
        device.findObject(By.res(context.packageName, "server_url")).text = base
        device.findObject(By.res(context.packageName, "bearer_token")).text = token
        click("Save settings")
        await { settings.serverUrl == base }
        assertEquals(token, SettingsStore(context).token())
        assertFalse(settings.preferences.getString("token", "")!!.contains(token))
        click("Test connection")
        await { settings.status == context.getString(R.string.connection_ready) }

        // A real microphone session on a headless, no-audio emulator must cancel silently.
        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("voicebridge://dictate"))
            .setPackage(context.packageName).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        await { DictationService.recording }
        await(15_000) { !DictationService.busy }
        assertEquals(context.getString(R.string.no_speech), settings.status)
        assertFalse(settings.pendingClip.exists())
        assertFalse(settings.recordingClip.exists())

        // Use the checked-in, licensed speech fixture for the actual receiver/transcriber path.
        val clip = File(context.cacheDir, "receiver-test.wav")
        try {
            instrumentation.context.assets.open("sample_dictation.wav").use { input ->
                clip.outputStream().use { input.copyTo(it) }
            }
            val client = DictationClient(base, token, true)
            client.checkHealth()
            val text = client.upload(clip)
            assertTrue("Expected dictation transcript, got: $text", text.contains("dictation", ignoreCase = true))
            assertFalse(clip.exists())
        } finally {
            clip.delete()
        }
    }

    private fun grant(permission: String) {
        val command = instrumentation.uiAutomation.executeShellCommand("pm grant ${context.packageName} $permission")
        android.os.ParcelFileDescriptor.AutoCloseInputStream(command).use { it.readBytes() }
        assertEquals(android.content.pm.PackageManager.PERMISSION_GRANTED, context.checkSelfPermission(permission))
    }

    private fun click(text: String) {
        UiScrollable(UiSelector().scrollable(true)).scrollIntoView(UiSelector().text(text))
        device.findObject(By.text(text)).click()
    }

    private fun await(timeout: Long = 10_000, condition: () -> Boolean) {
        val deadline = android.os.SystemClock.elapsedRealtime() + timeout
        while (!condition() && android.os.SystemClock.elapsedRealtime() < deadline) {
            android.os.SystemClock.sleep(100)
        }
        assertTrue("Timed out waiting for app state", condition())
    }
}
