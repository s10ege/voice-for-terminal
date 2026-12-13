package io.github.s10ege.voicebridge

import org.junit.Assert.*
import org.junit.Test

class SilenceDetectorTest {
    @Test fun trailingSilenceStopsAfterTwoSeconds() {
        val detector = SilenceDetector()
        assertNull(detector.process(-20.0, 0.0))
        assertNull(detector.process(-60.0, 1.0))
        assertNull(detector.process(-60.0, 2.99))
        assertEquals(SilenceDetector.Stop.SILENCE, detector.process(-60.0, 3.0))
    }

    @Test fun speechResetsTrailingSilence() {
        val detector = SilenceDetector()
        detector.process(-20.0, 0.0)
        detector.process(-60.0, 0.5)
        assertNull(detector.process(-30.0, 2.2))
        assertNull(detector.process(-60.0, 2.5))
        assertNull(detector.process(-60.0, 4.49))
        assertEquals(SilenceDetector.Stop.SILENCE, detector.process(-60.0, 4.5))
    }

    @Test fun noSpeechCancelsAtEightSecondsFromFirstSample() {
        val detector = SilenceDetector()
        assertNull(detector.process(-45.0, 10.0))
        assertFalse(detector.hasSpeech)
        assertNull(detector.process(-60.0, 17.99))
        assertEquals(SilenceDetector.Stop.NO_SPEECH, detector.process(-60.0, 18.0))
    }

    @Test fun thresholdIsStrictAndContinuousSpeechStopsAtCap() {
        val detector = SilenceDetector()
        detector.process(-45.0, 0.0)
        assertFalse(detector.hasSpeech)
        assertNull(detector.process(-44.9, 0.1))
        assertTrue(detector.hasSpeech)
        assertNull(detector.process(-20.0, 119.99))
        assertEquals(SilenceDetector.Stop.LIMIT, detector.process(-20.0, 120.0))
    }

    @Test fun hardCapTakesPriorityOverSpeech() {
        val detector = SilenceDetector()
        detector.process(-60.0, 5.0)
        assertEquals(SilenceDetector.Stop.LIMIT, detector.process(-20.0, 125.0))
    }
}
