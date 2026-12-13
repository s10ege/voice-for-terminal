package io.github.s10ege.voicebridge

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.view.WindowManager
import android.widget.Button
import android.widget.TextView

/** A visible activity preserves the user-interaction chain for microphone access. */
class DictateActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var state: TextView
    private lateinit var stop: Button
    private var started = false
    private val listener = SharedPreferences.OnSharedPreferenceChangeListener { _, _ -> refresh() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= 27) {
            setShowWhenLocked(true)
            setTurnScreenOn(true)
        } else {
            @Suppress("DEPRECATION")
            window.addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON)
        }
        started = savedInstanceState?.getBoolean("started") ?: false
        settings = SettingsStore(this)
        val page = screen()
        page.label(R.string.app_name, 28f)
        page.label(R.string.dictate_intro)
        state = page.label(R.string.ready, 22f).apply { id = R.id.dictation_state }
        stop = page.button(R.string.stop_and_send) {
            startService(Intent(this, DictationService::class.java).setAction(DictationService.ACTION_STOP))
        }
        page.button(R.string.open_settings) {
            startActivity(Intent(this, MainActivity::class.java))
            finish()
        }
        page.button(R.string.close) { finish() }
    }

    override fun onResume() {
        super.onResume()
        settings.preferences.registerOnSharedPreferenceChangeListener(listener)
        // Start only when visible, never from onCreate while still in the background.
        if (!started) {
            started = true
            val configured = try { settings.client(); true } catch (_: Exception) { false }
            if (!configured || checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                startActivity(Intent(this, MainActivity::class.java))
                finish()
                return
            }
            if (!DictationService.busy && !settings.pendingClip.exists()) {
                try {
                    startForegroundService(Intent(this, DictationService::class.java).setAction(DictationService.ACTION_START))
                } catch (_: Exception) {
                    settings.updateStatus(getString(R.string.setup_required))
                }
            }
        }
        refresh()
    }

    private fun refresh() {
        state.text = when {
            DictationService.recording -> getString(R.string.listening)
            DictationService.busy -> getString(R.string.uploading)
            settings.pendingClip.exists() -> getString(R.string.unsent_clip)
            else -> getString(R.string.ready)
        }
        stop.isEnabled = DictationService.recording
    }

    override fun onPause() {
        settings.preferences.unregisterOnSharedPreferenceChangeListener(listener)
        super.onPause()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putBoolean("started", started)
        super.onSaveInstanceState(outState)
    }
}
