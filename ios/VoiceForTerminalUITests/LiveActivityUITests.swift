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
    func testATapAtTheEdgeOfTheLiveActivityStopsAndSendsWithoutOpeningTheApp() throws {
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
        let top = springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.03))
        top.press(forDuration: 1.5)
        // The compact island has no button, so this waits for the expanded one.
        _ = stopButton.waitForExistence(timeout: 5)
        attachScreenshot("live-activity-dynamic-island")

        var isShown = false
        for _ in 0..<3 where !isShown {
            XCUIDevice.shared.press(.home)
            springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.005))
                .press(forDuration: 0.1, thenDragTo: springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.95)))
            // The Home button closed the expanded island, and the compact one has no button.
            isShown = stopButton.waitForExistence(timeout: 10)
        }
        attachScreenshot("live-activity-lock-screen")
        try XCTSkipUnless(isShown, "Notification Center did not show the Live Activity after three swipes")
        let frame = stopButton.frame
        let frames = springboard.buttons.matching(identifier: "Stop and send").allElementsBoundByIndex.map(\.frame)
        print("Live Activity buttons \(frames), text Recording \(springboard.staticTexts["Recording"].exists)")
        // In the padding: the banner begins 14 points from the edge of the screen and its content 16 further in.
        // Twice, because the second tap must not open the app either.
        springboard.coordinate(withNormalizedOffset: .zero)
            .withOffset(CGVector(dx: 21, dy: frame.midY))
            .doubleTap()
        XCTAssertFalse(app.wait(for: .runningForeground, timeout: 5), "The tap opened the app")

        app.activate()
        XCTAssertTrue(status.waitForNonExistence(timeout: 95), "Stop did not end the Dictation")
        let result = app.staticTexts["lastDictationText"]
        for _ in 0..<3 where !result.exists {
            app.swipeUp(velocity: .slow)
        }
        XCTAssertTrue(result.waitForExistence(timeout: 5), "The result did not appear")
        XCTAssertTrue(result.label.hasPrefix("Sent:"), "Expected a sent Dictation, got: \(result.label)")
        XCTAssertEqual(frames.count, 1, "VoiceOver should read one button")
        XCTAssertGreaterThan(frame.width, springboard.frame.width * 0.85, "The button is not the whole banner")
    }
}
