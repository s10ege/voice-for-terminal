import XCTest

/// Takes the pictures for the App Store page and the README from the real app, with made-up data only.
/// Runs only when `VOICE_FOR_TERMINAL_SCREENSHOT_DIR` names a folder on the Mac; other test runs skip it.
/// `ios/Scripts/app_store_screenshots.py` puts the line of text above each picture
/// and draws the one of the computer, which shows the same sentence.
final class AppStoreScreenshotTests: XCTestCase {
    private var folder = URL(fileURLWithPath: "/")

    override func setUpWithError() throws {
        continueAfterFailure = false
        guard let path = ProcessInfo.processInfo.environment["VOICE_FOR_TERMINAL_SCREENSHOT_DIR"], !path.isEmpty else {
            throw XCTSkip("Only the App Store screenshots job takes these pictures")
        }
        folder = URL(fileURLWithPath: path, isDirectory: true)
    }

    private func save(_ name: String) throws {
        // Let animations finish.
        Thread.sleep(forTimeInterval: 1.5)
        try XCUIScreen.main.screenshot().pngRepresentation.write(to: folder.appendingPathComponent("\(name).png"))
    }

    @MainActor
    private func launchPaired() throws -> XCUIApplication {
        let clip = try XCTUnwrap(
            Bundle(for: type(of: self)).url(forResource: "sample-dictation", withExtension: "m4a")
        )
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH"] = clip.path
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TOKEN"] = "example-token"
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TRANSCRIPT"] = try XCTUnwrap(
            ProcessInfo.processInfo.environment["VOICE_FOR_TERMINAL_SCREENSHOT_SENTENCE"]
        )
        // The test ends the Dictation itself, so that the recording state stays on screen.
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_AUTO_STOP_DELAY"] = "280"
        app.launch()
        return app
    }

    @MainActor
    private func startDictation(in app: XCUIApplication) {
        let button = app.buttons["dictateButton"]
        XCTAssertTrue(button.waitForExistence(timeout: 30), "Start Dictation button did not appear")
        XCTAssertTrue(button.isEnabled, "Start Dictation should be enabled with a paired Receiver")
        button.tap()
        XCTAssertTrue(
            app.staticTexts["dictationStatusLabel"].waitForExistence(timeout: 30),
            "The Dictation did not start"
        )
    }

    @MainActor
    func test1Dictation() throws {
        let app = try launchPaired()
        XCTAssertTrue(app.buttons["dictateButton"].waitForExistence(timeout: 30))
        try save("1-main-screen")

        startDictation(in: app)
        app.buttons["dictateButton"].tap()
        let transcript = app.staticTexts["lastDictationText"]
        for _ in 0..<4 where !transcript.waitForExistence(timeout: 3) || !transcript.isHittable {
            app.swipeUp(velocity: .slow)
        }
        XCTAssertTrue(transcript.label.hasPrefix("Sent:"), "Expected the Transcript, got: \(transcript.label)")
        try save("4-transcript")
    }

    @MainActor
    func test2ConnectionChoiceAndPairing() throws {
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_UNPAIRED"] = "1"
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_PAIRING_CODE"] = """
        {"v":2,"host":"example-host.local","port":8766,"fp":"\(String(repeating: "ab", count: 32))","token":"example-token"}
        """
        app.launch()

        let next = app.buttons["setupFlowNextButton"]
        XCTAssertTrue(next.waitForExistence(timeout: 30), "The setup flow did not open")
        next.tap()
        XCTAssertTrue(app.buttons["connectionModeSameWiFiButton"].waitForExistence(timeout: 30))
        try save("5-connection-choice")

        app.buttons["setupFlowSkipButton"].tap()
        let scan = app.buttons["scanPairingCodeButton"]
        XCTAssertTrue(scan.waitForExistence(timeout: 30))
        scan.tap()
        let alert = app.alerts["Pair with Receiver?"]
        XCTAssertTrue(alert.waitForExistence(timeout: 30), "Pairing did not ask for confirmation")
        try save("6-pairing")
        alert.buttons["Cancel"].tap()
    }

    /// The Lock Screen shows the clock of the Mac, not the time set for the status bar. The job sets that
    /// clock to a few minutes before 9:41 and runs this test on its own, which waits for the minute to start.
    @MainActor
    func test3LockScreen() throws {
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let app = try launchPaired()
        XCTAssertTrue(app.buttons["dictateButton"].waitForExistence(timeout: 60))

        lockAndWake()
        clearNotifications(in: springboard)
        XCUIDevice.shared.press(.home)
        // The app cannot come to the front while the Simulator still unlocks.
        Thread.sleep(forTimeInterval: 5)
        app.activate()

        try waitUntilNineFortyOne()
        startDictation(in: app)
        lockAndWake()
        let isShown = springboard.staticTexts["Recording"].waitForExistence(timeout: 30)
        try save("2-lock-screen")

        print("Lock Screen elements:\n\(springboard.debugDescription)")
        XCTAssertTrue(isShown, "The Lock Screen does not show the Live Activity")
        XCTAssertTrue(springboard.buttons["Stop and send"].exists, "The Live Activity has no Stop button")
        XCTAssertTrue(
            springboard.staticTexts.matching(NSPredicate(format: "label BEGINSWITH '9:41'")).firstMatch.exists,
            "The Lock Screen clock does not show 9:41"
        )
        XCTAssertFalse(notification(in: springboard).exists, "A notification is on the Lock Screen")
    }

    /// The first press locks, the second one wakes the Lock Screen. XCTest has no public call for this button.
    @MainActor
    private func lockAndWake() {
        let lockButton = NSSelectorFromString("pressLockButton")
        XCUIDevice.shared.perform(lockButton)
        Thread.sleep(forTimeInterval: 2)
        XCUIDevice.shared.perform(lockButton)
        Thread.sleep(forTimeInterval: 1)
    }

    /// iOS itself sends one on a new Simulator. Its label starts with the app and how long ago it came.
    @MainActor
    private func notification(in springboard: XCUIApplication) -> XCUIElement {
        springboard.buttons.matching(NSPredicate(format: "label CONTAINS ' ago, ' OR label CONTAINS 'now, '")).firstMatch
    }

    @MainActor
    private func clearNotifications(in springboard: XCUIApplication) {
        let item = notification(in: springboard)
        for _ in 0..<3 where item.waitForExistence(timeout: 5) {
            item.swipeLeft()
            let clear = springboard.buttons["Clear"]
            if clear.waitForExistence(timeout: 5) { clear.tap() }
        }
    }

    private func waitUntilNineFortyOne() throws {
        while true {
            let time = Calendar.current.dateComponents([.hour, .minute], from: Date())
            let minutes = (time.hour ?? 0) * 60 + (time.minute ?? 0)
            if minutes == 9 * 60 + 41 { return }
            guard (9 * 60 + 30..<9 * 60 + 41).contains(minutes) else {
                XCTFail("Set the clock of the Mac to a few minutes before 9:41 first")
                return
            }
            Thread.sleep(forTimeInterval: 0.5)
        }
    }
}
