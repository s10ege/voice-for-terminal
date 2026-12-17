import XCTest
@testable import VoiceForTerminal

final class SilenceDetectorTests: XCTestCase {
    func testContinuesDuringSpeech() {
        var detector = SilenceDetector(
            silenceThresholdDB: -45.0,
            silenceDuration: 2.0,
            initialNoSpeechTimeout: 5.0,
            maxDuration: 120.0
        )

        for step in 0..<20 {
            let decision = detector.processSample(powerDB: -18.0, at: Double(step) * 0.5)
            XCTAssertEqual(decision, .continueRecording)
        }
        XCTAssertTrue(detector.hasDetectedSpeech)
    }

    func testStopsAfterTwoSecondsOfSilenceFollowingSpeech() {
        var detector = SilenceDetector(
            silenceThresholdDB: -45.0,
            silenceDuration: 2.0,
            initialNoSpeechTimeout: 5.0,
            maxDuration: 120.0
        )

        XCTAssertEqual(detector.processSample(powerDB: -20.0, at: 0.0), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -22.0, at: 0.5), .continueRecording)
        // Silence starts at t = 1.0
        XCTAssertEqual(detector.processSample(powerDB: -60.0, at: 1.0), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -55.0, at: 2.9), .continueRecording)
        // 2.0s of continuous silence reached at t = 3.0
        XCTAssertEqual(detector.processSample(powerDB: -58.0, at: 3.0), .stop(.silenceAfterSpeech))
    }

    func testResumingSpeechResetsSilenceTimer() {
        var detector = SilenceDetector(
            silenceThresholdDB: -45.0,
            silenceDuration: 2.0,
            initialNoSpeechTimeout: 5.0,
            maxDuration: 120.0
        )

        XCTAssertEqual(detector.processSample(powerDB: -25.0, at: 0.0), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -60.0, at: 0.5), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -60.0, at: 2.0), .continueRecording)
        // Brief speech resets silence clock
        XCTAssertEqual(detector.processSample(powerDB: -30.0, at: 2.2), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -60.0, at: 2.5), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -60.0, at: 4.4), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -60.0, at: 4.5), .stop(.silenceAfterSpeech))
    }

    func testDefaultSilenceDurationIsTenSeconds() {
        var detector = SilenceDetector()

        XCTAssertEqual(detector.silenceDuration, 10.0)
        XCTAssertEqual(detector.processSample(powerDB: -20.0, at: 0.0), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -60.0, at: 1.0), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -55.0, at: 10.9), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -58.0, at: 11.0), .stop(.silenceAfterSpeech))
    }

    func testDefaultNoSpeechTimeoutIsEightSeconds() {
        var detector = SilenceDetector()

        XCTAssertEqual(detector.initialNoSpeechTimeout, 8.0)
        XCTAssertEqual(detector.processSample(powerDB: -60.0, at: 0.0), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -50.0, at: 7.9), .continueRecording)
        XCTAssertFalse(detector.hasDetectedSpeech)
        XCTAssertEqual(detector.processSample(powerDB: -50.0, at: 8.0), .stop(.noSpeechTimeout))
    }

    func testDefaultMaxDurationIsFiveMinutes() {
        var detector = SilenceDetector()

        XCTAssertEqual(detector.maxDuration, 300.0)
        XCTAssertEqual(detector.processSample(powerDB: -15.0, at: 0.0), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -15.0, at: 299.9), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -15.0, at: 300.0), .stop(.maxDurationReached))
    }

    func testMaxDurationCapStopsContinuousSpeech() {
        var detector = SilenceDetector(
            silenceThresholdDB: -45.0,
            silenceDuration: 2.0,
            initialNoSpeechTimeout: 5.0,
            maxDuration: 30.0
        )

        XCTAssertEqual(detector.processSample(powerDB: -15.0, at: 0.0), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -15.0, at: 29.9), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -15.0, at: 30.0), .stop(.maxDurationReached))
    }

    func testExactThresholdCountsAsSilenceAndSlightlyAboveCountsAsSpeech() {
        var detector = SilenceDetector(
            silenceThresholdDB: -45.0,
            silenceDuration: 2.0,
            initialNoSpeechTimeout: 5.0,
            maxDuration: 120.0
        )

        XCTAssertEqual(detector.processSample(powerDB: -45.0, at: 0.0), .continueRecording)
        XCTAssertFalse(detector.hasDetectedSpeech)

        XCTAssertEqual(detector.processSample(powerDB: -44.9, at: 0.5), .continueRecording)
        XCTAssertTrue(detector.hasDetectedSpeech)
    }

    func testResetClearsInternalState() {
        var detector = SilenceDetector(
            silenceThresholdDB: -45.0,
            silenceDuration: 2.0,
            initialNoSpeechTimeout: 5.0,
            maxDuration: 120.0
        )

        _ = detector.processSample(powerDB: -20.0, at: 0.0)
        _ = detector.processSample(powerDB: -60.0, at: 1.0)
        XCTAssertEqual(detector.processSample(powerDB: -60.0, at: 3.0), .stop(.silenceAfterSpeech))

        detector.reset()
        XCTAssertFalse(detector.hasDetectedSpeech)
        XCTAssertEqual(detector.processSample(powerDB: -60.0, at: 10.0), .continueRecording)
        XCTAssertEqual(detector.processSample(powerDB: -60.0, at: 14.9), .continueRecording)
    }
}
