import XCTest

final class DictationDemoUITests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
    }

    @MainActor
    func testDictationWithBundledSampleClipShowsTranscript() throws {
        let bundle = Bundle(for: type(of: self))
        guard let clipURL = bundle.url(forResource: "sample-dictation", withExtension: "m4a") else {
            XCTFail("Missing bundled sample-dictation.m4a resource in \(bundle.bundlePath)")
            return
        }

        let env = ProcessInfo.processInfo.environment
        let baseURL = env["VOICE_FOR_TERMINAL_BASE_URL"] ?? "http://localhost:8765"
        let token = env["VOICE_FOR_TERMINAL_TOKEN"] ?? "voice-for-terminal-simulator-demo-token"

        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_BASE_URL"] = baseURL
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TOKEN"] = token
        app.launchEnvironment["VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH"] = clipURL.path
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TIMEOUT"] = "90"
        app.launch()

        let testConnectionButton = app.buttons["testConnectionButton"]
        XCTAssertTrue(testConnectionButton.waitForExistence(timeout: 15), "Test Connection button did not appear")

        // Brief pause so the recorded video clearly shows the initial configured screen.
        Thread.sleep(forTimeInterval: 0.7)

        testConnectionButton.tap()
        let connectionStatus = app.staticTexts["connectionStatusLabel"]
        // A busy Mac can lose the tap: then the button is still on and there is no result. During a test the
        // button is off, so a test without a result still fails.
        for _ in 0..<2 {
            if connectionStatus.waitForExistence(timeout: 15) { break }
            guard testConnectionButton.isEnabled, !connectionStatus.exists else { break }
            testConnectionButton.tap()
        }
        XCTAssertTrue(connectionStatus.waitForExistence(timeout: 15), "Health check confirmation did not appear")

        // The first network request of a fresh Simulator can be slower than the app waits,
        // so a time-out gets at most two more taps. Any other message fails at once.
        for _ in 0..<2 where connectionStatus.label == "Cannot reach Receiver: The request timed out." {
            testConnectionButton.tap()
            // The app removes the old result while it tests. The new one may be there already.
            _ = connectionStatus.waitForNonExistence(timeout: 2)
            XCTAssertTrue(connectionStatus.waitForExistence(timeout: 15), "No new health check result appeared")
        }
        XCTAssertTrue(
            connectionStatus.label.contains("Connected"),
            "Expected connected status, got: \(connectionStatus.label)"
        )

        Thread.sleep(forTimeInterval: 0.6)

        let dictateButton = app.buttons["dictateButton"]
        XCTAssertTrue(dictateButton.waitForExistence(timeout: 5), "Start Dictation button did not appear")
        XCTAssertTrue(dictateButton.isEnabled, "Start Dictation button should be enabled when configured")
        dictateButton.tap()

        // Wait through the 2s recording window and initial upload before polling
        // so XCTest accessibility snapshots do not compete for CI runner CPU.
        Thread.sleep(forTimeInterval: 3.0)

        // Wait for Recording -> Sending to finish against the localhost Whisper receiver.
        let dictationStatus = app.staticTexts["dictationStatusLabel"]
        XCTAssertTrue(dictationStatus.waitForNonExistence(timeout: 95), "Dictation did not finish")

        let errorLabel = app.staticTexts["dictationErrorLabel"]
        XCTAssertFalse(errorLabel.exists, "Dictation failed: \(errorLabel.label)")

        // The Form only builds the rows that are on screen, and the "Last Dictation" row
        // sits below the fold, so scroll it into view before reading the transcript.
        let transcriptLabel = app.staticTexts["lastDictationText"]
        for _ in 0..<3 where !transcriptLabel.exists {
            app.swipeUp(velocity: .slow)
        }
        XCTAssertTrue(transcriptLabel.waitForExistence(timeout: 5), "Returned transcript did not appear on screen")

        let renderedText = transcriptLabel.label
        XCTAssertTrue(
            renderedText.hasPrefix("Sent:"),
            "Expected successful 'Sent:' status, got: \(renderedText)"
        )

        let normalized = renderedText.lowercased()
        XCTAssertTrue(
            normalized.contains("unit test") && normalized.contains("pull request") && normalized.contains("green"),
            "Expected Whisper transcript of sample clip, got: \(renderedText)"
        )

        // Hold briefly so viewers of the simulator recording can read the transcript.
        Thread.sleep(forTimeInterval: 2.5)
    }
}
