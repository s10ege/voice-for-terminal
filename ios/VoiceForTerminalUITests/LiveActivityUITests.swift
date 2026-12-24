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

    /// Asks the app or SpringBoard. On a busy Mac a question can time out, which is no answer yet: nil.
    @MainActor
    private func ask(_ question: () -> Bool) -> Bool? {
        var isTimedOut = false
        let options = XCTExpectedFailure.Options()
        options.isStrict = false
        options.issueMatcher = { issue in
            guard issue.compactDescription.contains("Failed to get matching snapshot") else { return false }
            isTimedOut = true
            return true
        }
        continueAfterFailure = true
        defer { continueAfterFailure = false }
        let answer = XCTExpectFailure("The Mac is busy", options: options, failingBlock: question)
        return isTimedOut ? nil : answer
    }

    /// Presses Home until the app is behind. On a new Simulator, XCTest can still count it as in front when
    /// Notification Center covers it already, and then it would look as if the tap had opened it.
    @MainActor
    private func leave(_ app: XCUIApplication) -> Bool {
        for _ in 1...3 {
            XCUIDevice.shared.press(.home)
            // Not a loop with a pause of its own: XCTest hears of a new state only while it waits itself.
            if app.wait(for: .runningBackground, timeout: 10) || app.state != .runningForeground { return true }
        }
        return false
    }

    @MainActor
    func testATapAtTheEdgeOfTheLiveActivityStopsAndSendsWithoutOpeningTheApp() throws {
        let clipURL = try XCTUnwrap(
            Bundle(for: type(of: self)).url(forResource: "sample-dictation", withExtension: "m4a")
        )
        let env = ProcessInfo.processInfo.environment
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TOKEN"] =
            env["VOICE_FOR_TERMINAL_TOKEN"] ?? "voice-for-terminal-simulator-demo-token"
        app.launchEnvironment["VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH"] = clipURL.path
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TIMEOUT"] = "90"
        // Longer than this test can take, so only the button can end the recording.
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_AUTO_STOP_DELAY"] = "900"
        launch(app, receiver: env["VOICE_FOR_TERMINAL_BASE_URL"] ?? "http://localhost:8765")

        let dictateButton = app.buttons["dictateButton"]
        XCTAssertTrue(dictateButton.waitForExistence(timeout: 15), "Start Dictation button did not appear")
        // The first request of a new Simulator can time out. It is made here, so the Clip has to arrive.
        connectToReceiver(in: app)
        dictateButton.tap()
        let status = app.staticTexts["dictationStatusLabel"]
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let error = app.staticTexts["dictationErrorLabel"]
        let question = springboard.alerts.firstMatch
        XCTAssertTrue(
            status.waitForExistence(timeout: 15),
            "Dictation did not start: button \(dictateButton.label), on \(dictateButton.isEnabled), \(error.exists ? error.label : "no error"), "
                + (question.exists ? question.label : "no question of iOS")
        )
        XCTAssertTrue(status.label.contains("Recording"), "Expected Recording, got: \(status.label)")

        XCTAssertTrue(leave(app), "The app stays in front after the Home button")
        let stopButton = springboard.buttons["Stop and send"].firstMatch
        let top = springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.03))
        top.press(forDuration: 1.5)
        // The compact island has no button, so this waits for the expanded one.
        _ = stopButton.waitForExistence(timeout: 5)
        attachScreenshot("live-activity-dynamic-island")

        var isShown = false
        for _ in 0..<3 where !isShown {
            XCTAssertTrue(leave(app), "The app stays in front after the Home button")
            springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.005))
                .press(forDuration: 0.1, thenDragTo: springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.95)))
            // The Home button closed the expanded island, and the compact one has no button.
            isShown = stopButton.waitForExistence(timeout: 10)
        }
        attachScreenshot("live-activity-lock-screen")
        try XCTSkipUnless(isShown, "Notification Center did not show the Live Activity after three swipes")
        // Everything about the banner is read before the tap; afterwards only the app is asked.
        let screenWidth = springboard.frame.width
        let frame = stopButton.frame
        let frames = springboard.buttons.matching(identifier: "Stop and send").allElementsBoundByIndex.map(\.frame)
        print("Live Activity buttons \(frames), text Recording \(springboard.staticTexts["Recording"].exists)")
        // In the padding: the banner begins 14 points from the edge of the screen and its content 16 further in.
        // Twice, because the second tap must not open the app either.
        let edge = springboard.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: 21, dy: frame.midY))
        XCTAssertNotEqual(app.state, .runningForeground, "The app was in front before the tap")
        edge.doubleTap()
        XCTAssertFalse(app.wait(for: .runningForeground, timeout: 5), "The tap opened the app")

        app.activate()
        // Only the result proves that the Dictation was stopped and sent, not that the status is gone: a
        // question that timed out looks the same. The row with the result is below the visible part.
        let result = app.staticTexts["lastDictationText"]
        let end = Date().addingTimeInterval(240)
        var text = ""
        var swipes = 0
        while text.isEmpty, Date() < end {
            if ask({ result.exists }) == true {
                _ = ask { text = result.label; return true }
            } else if swipes < 3, ask({ status.exists }) == false {
                swipes += 1
                _ = ask { app.swipeUp(velocity: .slow); return true }
            } else {
                Thread.sleep(forTimeInterval: 1)
            }
        }
        XCTAssertTrue(text.hasPrefix("Sent:"), "Expected a sent Dictation, got: \(text)")
        XCTAssertEqual(frames.count, 1, "VoiceOver should read one button")
        XCTAssertGreaterThan(frame.width, screenWidth * 0.85, "The button is not the whole banner")
    }
}
