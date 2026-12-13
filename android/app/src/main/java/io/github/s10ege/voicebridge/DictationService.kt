package io.github.s10ege.voicebridge

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import java.util.concurrent.Executors

/** Owns one capture/upload at a time, including requests from every entry point. */
class DictationService : Service() {
    private val worker = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())
    private lateinit var settings: SettingsStore
    private var recorder: AudioRecorder? = null
    private var destroyed = false
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onCreate() {
        super.onCreate()
        settings = SettingsStore(this)
        getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel(CHANNEL, getString(R.string.channel_name), NotificationManager.IMPORTANCE_LOW))
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            recorder?.stop()
            if (!busy) stopSelf()
            return START_NOT_STICKY
        }
        if (busy) return START_NOT_STICKY
        busy = true
        try {
            val retry = intent?.action == ACTION_RETRY
            recording = !retry
            foreground(getString(if (retry) R.string.uploading else R.string.listening))
            getSystemService(NotificationManager::class.java).cancel(FAILURE_NOTIFICATION_ID)
            check(checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                getString(R.string.microphone_required)
            }
            wakeLock = getSystemService(PowerManager::class.java)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "voicebridge:dictation").apply {
                    acquire(300_000L)
                }
            val client = settings.client()
            recorder = if (retry) null else AudioRecorder()
            publish(getString(if (retry) R.string.uploading else R.string.listening))
            worker.execute {
                var sent = false
                val message = try {
                    if (!retry) {
                        val hasSpeech = recorder!!.record(settings.recordingClip)
                        if (!hasSpeech) {
                            settings.recordingClip.delete()
                            main.post { if (!destroyed) finishWith(getString(R.string.no_speech), false) }
                            return@execute
                        }
                        if (!settings.recordingClip.renameTo(settings.pendingClip)) {
                            settings.recordingClip.delete()
                            main.post { if (!destroyed) finishWith(getString(R.string.cannot_keep_clip), true) }
                            return@execute
                        }
                        main.post {
                            if (!destroyed) {
                                recording = false
                                publish(getString(R.string.uploading))
                                foreground(getString(R.string.uploading))
                            }
                        }
                    }
                    val transcript = client.upload(settings.pendingClip)
                    sent = true
                    settings.saveTranscript(transcript)
                    getString(if (transcript.isEmpty()) R.string.empty_transcript else R.string.sent)
                } catch (_: java.io.IOException) {
                    // Do not surface exception details: network libraries may include private URLs.
                    getString(R.string.upload_or_record_failed)
                } catch (_: Exception) {
                    getString(R.string.dictation_failed)
                }
                settings.recordingClip.delete()
                main.post { if (!destroyed) finishWith(message, !sent) }
            }
        } catch (_: Exception) {
            DictationWidget.refresh(this)
            finishWith(getString(R.string.setup_required), true)
        }
        return START_NOT_STICKY
    }

    private fun publish(message: String) { settings.updateStatus(message) }

    private fun finishWith(message: String, failed: Boolean) {
        recorder = null
        releaseWakeLock()
        recording = false
        busy = false
        publish(message)
        stopForeground(STOP_FOREGROUND_REMOVE)
        if (failed) {
            val open = PendingIntent.getActivity(this, 4, Intent(this, MainActivity::class.java),
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
            getSystemService(NotificationManager::class.java).notify(FAILURE_NOTIFICATION_ID,
                Notification.Builder(this, CHANNEL)
                    .setSmallIcon(R.drawable.ic_microphone)
                    .setContentTitle(getString(R.string.not_sent))
                    .setContentText(message)
                    .setStyle(Notification.BigTextStyle().bigText(message))
                    .setContentIntent(open)
                    .setAutoCancel(true)
                    .setCategory(Notification.CATEGORY_ERROR)
                    .build())
        }
        stopSelf()
    }

    private fun foreground(message: String) {
        val content = PendingIntent.getActivity(this, 0, Intent(this, DictateActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val notification = Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_microphone)
            .setContentTitle(getString(R.string.app_name))
            .setContentText(message)
            .setContentIntent(content)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setCategory(Notification.CATEGORY_SERVICE)
        if (recording) {
            val stop = PendingIntent.getService(this, 1,
                Intent(this, DictationService::class.java).setAction(ACTION_STOP),
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
            notification.addAction(Notification.Action.Builder(null, getString(R.string.stop_and_send), stop).build())
        }
        if (Build.VERSION.SDK_INT >= 30) {
            startForeground(NOTIFICATION_ID, notification.build(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } else {
            startForeground(NOTIFICATION_ID, notification.build())
        }
    }

    override fun onDestroy() {
        destroyed = true
        recorder?.stop()
        worker.shutdownNow()
        releaseWakeLock()
        recording = false
        busy = false
        super.onDestroy()
    }

    private fun releaseWakeLock() {
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        const val ACTION_START = "io.github.s10ege.voicebridge.START"
        const val ACTION_RETRY = "io.github.s10ege.voicebridge.RETRY"
        const val ACTION_STOP = "io.github.s10ege.voicebridge.STOP"
        private const val CHANNEL = "dictation"
        private const val NOTIFICATION_ID = 1
        private const val FAILURE_NOTIFICATION_ID = 2
        @Volatile var busy = false
            private set
        @Volatile var recording = false
            private set
    }
}
