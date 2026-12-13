package io.github.s10ege.voicebridge

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.text.InputType
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import java.util.concurrent.Executors

class MainActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var server: EditText
    private lateinit var token: EditText
    private lateinit var status: TextView
    private lateinit var permissions: TextView
    private lateinit var transcript: TextView
    private lateinit var retry: Button
    private lateinit var discard: Button
    private lateinit var dictate: Button
    private lateinit var save: Button
    private lateinit var test: Button
    private val worker = Executors.newSingleThreadExecutor()
    private var testing = false
    private val listener = SharedPreferences.OnSharedPreferenceChangeListener { _, _ -> refresh() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Settings contain credentials and transcripts; exclude screenshots and recents previews.
        window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        settings = SettingsStore(this)
        val page = screen()
        page.label(R.string.app_name, 28f)
        page.label(R.string.settings_intro)
        page.label(R.string.server_url)
        server = EditText(this).apply {
            id = R.id.server_url
            hint = getString(R.string.server_hint)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setSingleLine()
            setText(settings.serverUrl)
        }
        page.addView(server)
        page.label(R.string.bearer_token)
        token = EditText(this).apply {
            id = R.id.bearer_token
            hint = getString(R.string.token_hint)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            isSaveEnabled = false
            importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
            setSingleLine()
        }
        page.addView(token)
        save = page.button(R.string.save_settings) {
            try {
                settings.save(server.text.toString(), token.text.toString())
                token.text.clear()
                settings.updateStatus(getString(R.string.settings_saved))
            } catch (_: Exception) {
                settings.updateStatus(getString(R.string.settings_save_failed))
            }
        }
        test = page.button(R.string.test_connection) { testConnection() }
        permissions = page.label(R.string.permissions)
        page.button(R.string.grant_permissions) { requestPermissions() }
        dictate = page.button(R.string.start_dictation) {
            startActivity(Intent(this, DictateActivity::class.java))
        }
        status = page.label(R.string.ready).apply {
            id = R.id.status
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
        }
        page.label(R.string.retry_warning)
        retry = page.button(R.string.retry_clip) {
            if (hasMicrophonePermission()) {
                startForegroundService(Intent(this, DictationService::class.java).setAction(DictationService.ACTION_RETRY))
            } else {
                requestPermissions()
            }
        }
        discard = page.button(R.string.discard_clip) {
            AlertDialog.Builder(this).setMessage(R.string.discard_confirmation)
                .setNegativeButton(android.R.string.cancel, null)
                .setPositiveButton(R.string.discard_clip) { _, _ ->
                    if (!DictationService.busy) {
                        if (settings.pendingClip.delete()) settings.updateStatus(getString(R.string.discarded))
                        refresh()
                    }
                }.show()
        }
        page.label(R.string.last_transcript, 20f)
        transcript = page.label(R.string.no_transcript).apply { setTextIsSelectable(true) }
    }

    override fun onResume() {
        super.onResume()
        settings.preferences.registerOnSharedPreferenceChangeListener(listener)
        DictationWidget.refresh(this)
        refresh()
    }

    override fun onPause() {
        settings.preferences.unregisterOnSharedPreferenceChangeListener(listener)
        super.onPause()
    }

    private fun refresh() {
        val busy = DictationService.busy
        val pending = settings.pendingClip.exists()
        val previous = settings.status
        status.text = when {
            busy -> previous
            pending -> getString(R.string.unsent_clip)
            previous == getString(R.string.listening) || previous == getString(R.string.uploading) ->
                getString(R.string.interrupted)
            else -> previous.ifEmpty { getString(R.string.ready) }
        }
        permissions.text = getString(R.string.permission_status,
            getString(if (hasMicrophonePermission()) R.string.granted else R.string.required),
            getString(if (Build.VERSION.SDK_INT < 33 ||
                checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED)
                R.string.granted else R.string.denied))
        transcript.text = settings.lastTranscript.ifEmpty { getString(R.string.no_transcript) }
        retry.isEnabled = pending && !busy
        discard.isEnabled = pending && !busy
        dictate.isEnabled = !busy
        save.isEnabled = !busy && !testing
        test.isEnabled = !busy && !testing
    }

    private fun testConnection() {
        try {
            settings.save(server.text.toString(), token.text.toString())
            token.text.clear()
        } catch (_: Exception) {
            settings.updateStatus(getString(R.string.settings_save_failed))
            return
        }
        testing = true
        settings.updateStatus(getString(R.string.testing_connection))
        refresh()
        worker.execute {
            val message = try {
                settings.client().checkHealth()
                getString(R.string.connection_ready)
            } catch (_: Exception) {
                getString(R.string.connection_failed)
            }
            runOnUiThread {
                if (!isDestroyed) {
                    testing = false
                    settings.updateStatus(message)
                    refresh()
                }
            }
        }
    }

    private fun requestPermissions() {
        val needed = mutableListOf<String>()
        if (!hasMicrophonePermission()) needed.add(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            needed.add(Manifest.permission.POST_NOTIFICATIONS)
        }
        if (needed.isNotEmpty()) requestPermissions(needed.toTypedArray(), 1)
        else refresh()
    }

    private fun hasMicrophonePermission() =
        checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        DictationWidget.refresh(this)
        refresh()
    }

    override fun onDestroy() {
        worker.shutdownNow()
        super.onDestroy()
    }
}
