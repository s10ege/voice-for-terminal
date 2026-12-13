package io.github.s10ege.voicebridge

/** Same energy and timing rules as the Swift client; timestamps are seconds. */
class SilenceDetector {
    enum class Stop { SILENCE, NO_SPEECH, LIMIT }

    var hasSpeech = false
        private set
    private var origin: Double? = null
    private var silenceStart: Double? = null

    fun process(powerDb: Double, timestamp: Double): Stop? {
        val start = origin ?: timestamp.also { origin = it }
        val elapsed = (timestamp - start).coerceAtLeast(0.0)
        if (elapsed >= 120.0) return Stop.LIMIT
        if (powerDb > -45.0) {
            hasSpeech = true
            silenceStart = null
        } else if (hasSpeech) {
            val silence = silenceStart ?: timestamp.also { silenceStart = it }
            if (timestamp - silence >= 2.0) return Stop.SILENCE
        } else if (elapsed >= 8.0) {
            return Stop.NO_SPEECH
        }
        return null
    }
}
