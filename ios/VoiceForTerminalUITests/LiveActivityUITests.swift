import XCTest

final class LiveActivityUITests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
    }

    private func attachScreenshot(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    @MainActor
    func testStopButtonInTheLiveActivityStopsAndSends() throws {
        let clipURL = try XCTUnwrap(
            Bundle(for: type(of: self)).url(forResource: "sample-dictation", withExtension: "m4a")
        )
        let env = ProcessInfo.processInfo.environment
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_BASE_URL"] =
            env["VOICE_FOR_TERMINAL_BASE_URL"] ?? "http://localhost:8765"
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TOKEN"] =
            env["VOICE_FOR_TERMINAL_TOKEN"] ?? "voice-for-terminal-simulator-demo-token"
        app.launchEnvironment["VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH"] = clipURL.path
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TIMEOUT"] = "90"
        // Long enough that only the button can end the recording.
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_AUTO_STOP_DELAY"] = "280"
        app.launch()

        let dictateButton = app.buttons["dictateButton"]
        XCTAssertTrue(dictateButton.waitForExistence(timeout: 15), "Start Dictation button did not appear")
        dictateButton.tap()
        let status = app.staticTexts["dictationStatusLabel"]
        XCTAssertTrue(status.waitForExistence(timeout: 15), "Dictation did not start")
        XCTAssertTrue(status.label.contains("Recording"), "Expected Recording, got: \(status.label)")

        XCUIDevice.shared.press(.home)
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let stopButton = springboard.buttons["Stop and send"].firstMatch
        let activityTitle = springboard.descendants(matching: .any)
            .matching(NSPredicate(format: "label CONTAINS %@", "Recording")).firstMatch
        let top = springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.03))
        top.press(forDuration: 1.5)
        _ = activityTitle.waitForExistence(timeout: 5)
        attachScreenshot("live-activity-dynamic-island")
        XCUIDevice.shared.press(.home)

        springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.005))
            .press(forDuration: 0.1, thenDragTo: springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.95)))
        let isShown = activityTitle.waitForExistence(timeout: 15)
        attachScreenshot("live-activity-lock-screen")
        try XCTSkipUnless(isShown, "This Simulator does not show the Live Activity in Notification Center")
        // The title can be there before the button is. The screen's elements go into the log if it never appears.
        XCTAssertTrue(
            stopButton.waitForExistence(timeout: 15),
            "The Live Activity has no Stop button:\n\(springboard.debugDescription)"
        )
        XCTAssertGreaterThanOrEqual(stopButton.frame.height.rounded(), 44)
        stopButton.tap()

        app.activate()
        XCTAssertTrue(status.waitForNonExistence(timeout: 95), "Stop did not end the Dictation")
        let result = app.staticTexts["lastDictationText"]
        for _ in 0..<3 where !result.exists {
            app.swipeUp(velocity: .slow)
        }
        XCTAssertTrue(result.waitForExistence(timeout: 5), "The result did not appear")
        XCTAssertTrue(result.label.hasPrefix("Sent:"), "Expected a sent Dictation, got: \(result.label)")
    }
}
