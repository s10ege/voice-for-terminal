import XCTest

/// Takes the pictures for the App Store page from the real app, with made-up data only.
/// Runs only when `VOICE_FOR_TERMINAL_SCREENSHOT_DIR` names a folder on the Mac; other test runs skip it.
/// `ios/Scripts/app_store_screenshots.py` puts the line of text above each picture.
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
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TRANSCRIPT"] =
            "Rename the function to load settings and add a test for an empty file."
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
        try save("2-dictation")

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

    /// Last, because it leaves the Simulator locked.
    @MainActor
    func test3LockScreen() throws {
        let app = try launchPaired()
        startDictation(in: app)

        // The first press locks, the second one wakes the Lock Screen. XCTest has no public call for this button.
        let lockButton = NSSelectorFromString("pressLockButton")
        XCUIDevice.shared.perform(lockButton)
        Thread.sleep(forTimeInterval: 2)
        XCUIDevice.shared.perform(lockButton)

        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let listening = springboard.descendants(matching: .any)
            .matching(NSPredicate(format: "label CONTAINS 'Listening'")).firstMatch
        let isShown = listening.waitForExistence(timeout: 30)
        // iOS asks once below the first Live Activity whether the app may show them.
        let allow = springboard.buttons["Allow"]
        if allow.exists { allow.tap() }
        print("Lock Screen elements:\n\(springboard.debugDescription)")
        XCTAssertTrue(isShown, "The Lock Screen does not show the Live Activity")
        try save("3-lock-screen")
    }
}
