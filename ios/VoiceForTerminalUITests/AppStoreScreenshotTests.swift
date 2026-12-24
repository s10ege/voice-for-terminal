import XCTest

/// Takes the screens for the pictures on the App Store page and in the README from the real app, with
/// made-up data only. Runs only when `VOICE_FOR_TERMINAL_SCREENSHOT_DIR` names a folder on the Mac; other
/// test runs skip it. `ios/Scripts/app_store_screenshots.py` makes the pictures from these screens.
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
    func test1MainScreen() throws {
        let app = try launchPaired()
        let button = app.buttons["dictateButton"]
        XCTAssertTrue(button.waitForExistence(timeout: 60), "Start Dictation button did not appear")
        XCTAssertTrue(button.isEnabled, "Start Dictation should be enabled with a paired Receiver")
        try save("1-main-screen")
    }

    @MainActor
    func test2Pairing() throws {
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_UNPAIRED"] = "1"
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_PAIRING_CODE"] = try XCTUnwrap(
            ProcessInfo.processInfo.environment["VOICE_FOR_TERMINAL_SCREENSHOT_PAIRING_CODE"]
        )
        app.launch()

        let skip = app.buttons["setupFlowSkipButton"]
        XCTAssertTrue(skip.waitForExistence(timeout: 60), "The setup flow did not open")
        skip.tap()
        let scan = app.buttons["scanPairingCodeButton"]
        XCTAssertTrue(scan.waitForExistence(timeout: 30))
        scan.tap()
        let alert = app.alerts["Pair with Receiver?"]
        XCTAssertTrue(alert.waitForExistence(timeout: 30), "Pairing did not ask for confirmation")
        try save("2-pairing")
        alert.buttons["Cancel"].tap()
    }

    /// The Lock Screen shows the clock of the Mac, not the time set for the status bar. The job sets that
    /// clock to a few minutes before 9:41 and runs this test on its own, which waits for the minute to start.
    @MainActor
    func test3LockScreen() throws {
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let clock = springboard.staticTexts.matching(NSPredicate(format: "label BEGINSWITH '9:41'")).firstMatch
        let app = try launchPaired()
        XCTAssertTrue(app.buttons["dictateButton"].waitForExistence(timeout: 60))

        lockAndWake()
        clearNotifications(in: springboard)
        unlock(app)

        try waitUntilNineFortyOne()
        lockAndWake()
        XCTAssertTrue(clock.waitForExistence(timeout: 10), "The Lock Screen clock does not show 9:41")
        // The script draws the round widget below the clock.
        let clockBottom = clock.frame.maxY / springboard.frame.height
        try save("3-lock-screen-widget")
        try Data("\(clockBottom)".utf8).write(to: folder.appendingPathComponent("clock-bottom.txt"))
        unlock(app)

        app.buttons["dictateButton"].tap()
        XCTAssertTrue(
            app.staticTexts["dictationStatusLabel"].waitForExistence(timeout: 15),
            "The Dictation did not start"
        )
        lockAndWake()
        let isShown = springboard.staticTexts["Recording"].waitForExistence(timeout: 15)
        try save("4-lock-screen-recording")

        print("Lock Screen elements:\n\(springboard.debugDescription)")
        XCTAssertTrue(isShown, "The Lock Screen does not show the Live Activity")
        XCTAssertTrue(springboard.buttons["Stop and send"].exists, "The Live Activity has no Stop button")
        XCTAssertTrue(clock.exists, "The Lock Screen clock does not show 9:41")
        XCTAssertFalse(notification(in: springboard).exists, "A notification is on the Lock Screen")
    }

    @MainActor
    private func launchPaired() throws -> XCUIApplication {
        let clip = try XCTUnwrap(
            Bundle(for: type(of: self)).url(forResource: "sample-dictation", withExtension: "m4a")
        )
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH"] = clip.path
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TOKEN"] = "example-token"
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TRANSCRIPT"] = "An invented sentence."
        // Long enough that the Dictation still records when the Lock Screen is shown.
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_AUTO_STOP_DELAY"] = "280"
        app.launch()
        return app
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

    @MainActor
    private func unlock(_ app: XCUIApplication) {
        XCUIDevice.shared.press(.home)
        // The app cannot come to the front while the Simulator still unlocks.
        Thread.sleep(forTimeInterval: 5)
        app.activate()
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
