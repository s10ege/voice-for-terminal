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
        let baseURL = env["VOICEBRIDGE_BASE_URL"] ?? "http://localhost:8765"
        let token = env["VOICEBRIDGE_TOKEN"] ?? "voicebridge-simulator-demo-token"

        let app = XCUIApplication()
        app.launchArguments.append("--use-sample-clip")
        app.launchEnvironment["VOICEBRIDGE_TEST_BASE_URL"] = baseURL
        app.launchEnvironment["VOICEBRIDGE_TEST_TOKEN"] = token
        app.launchEnvironment["VOICEBRIDGE_SAMPLE_CLIP_PATH"] = clipURL.path
        app.launchEnvironment["VOICEBRIDGE_SAMPLE_CLIP_DELAY"] = "2.0"
        app.launchEnvironment["VOICEBRIDGE_TEST_TIMEOUT"] = "90"
        app.launch()

        let testConnectionButton = app.buttons["testConnectionButton"]
        XCTAssertTrue(testConnectionButton.waitForExistence(timeout: 15), "Test Connection button did not appear")

        // Brief pause so the recorded video clearly shows the initial configured screen.
        Thread.sleep(forTimeInterval: 0.7)

        testConnectionButton.tap()
        let connectionStatus = app.staticTexts["connectionStatusLabel"]
        XCTAssertTrue(connectionStatus.waitForExistence(timeout: 10), "Health check confirmation did not appear")
        XCTAssertTrue(
            connectionStatus.label.contains("Connected"),
            "Expected connected status, got: \(connectionStatus.label)"
        )

        Thread.sleep(forTimeInterval: 0.6)

        let dictateButton = app.buttons["dictateButton"]
        XCTAssertTrue(dictateButton.waitForExistence(timeout: 5), "Start Dictation button did not appear")
        XCTAssertTrue(dictateButton.isEnabled, "Start Dictation button should be enabled when configured")
        dictateButton.tap()

        // Wait through the 2s listening window and initial upload before polling
        // so XCTest accessibility snapshots do not compete for CI runner CPU.
        Thread.sleep(forTimeInterval: 3.0)

        // Wait for Listening -> Sending -> Sent transcript from the localhost Whisper receiver.
        let transcriptLabel = app.staticTexts["lastDictationText"]
        if !transcriptLabel.waitForExistence(timeout: 95) {
            let errorLabel = app.staticTexts["dictationErrorLabel"]
            let errorInfo = errorLabel.exists ? " (UI error: \(errorLabel.label))" : ""
            XCTFail("Returned transcript did not appear on screen\(errorInfo)")
            return
        }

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
