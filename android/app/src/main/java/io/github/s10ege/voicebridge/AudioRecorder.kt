package io.github.s10ege.voicebridge

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import java.io.File
import java.io.IOException
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.log10
import kotlin.math.sqrt

class AudioRecorder {
    private val stopRequested = AtomicBoolean(false)

    fun stop() { stopRequested.set(true) }

    /** Caller checks RECORD_AUDIO and starts the microphone foreground service first. */
    @SuppressLint("MissingPermission")
    fun record(file: File): Boolean {
        val minimum = AudioRecord.getMinBufferSize(16000,
            AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        if (minimum <= 0) throw IOException("16 kHz microphone recording is unavailable.")
        val input = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, 16000,
            AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(minimum * 2, 1280))
        val detector = SilenceDetector()
        detector.process(-160.0, 0.0)
        try {
            if (input.state != AudioRecord.STATE_INITIALIZED) throw IOException("Cannot open microphone.")
            WavFile(file).use { output ->
                input.startRecording()
                if (input.recordingState != AudioRecord.RECORDSTATE_RECORDING) {
                    throw IOException("Microphone did not start.")
                }
                val buffer = ShortArray(320)
                var samples = 0L
                while (!stopRequested.get() && !Thread.currentThread().isInterrupted) {
                    val remaining = (16000L * 120 - samples).toInt()
                    val count = input.read(buffer, 0, minOf(buffer.size, remaining), AudioRecord.READ_BLOCKING)
                    if (count <= 0) throw IOException("Microphone stopped providing audio.")
                    output.append(buffer, count)
                    samples += count
                    var squared = 0.0
                    for (i in 0 until count) {
                        val normalized = buffer[i].toDouble() / 32768.0
                        squared += normalized * normalized
                    }
                    val db = 20 * log10(sqrt(squared / count).coerceAtLeast(1e-8))
                    if (detector.process(db, samples / 16000.0) != null) break
                }
            }
            return detector.hasSpeech
        } finally {
            if (input.recordingState == AudioRecord.RECORDSTATE_RECORDING) input.stop()
            input.release()
        }
    }
}
