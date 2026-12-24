import UIKit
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
        XCTAssertTrue(notification.waitForNonExistence(timeout: 20), "A notification covers the app")

        // iOS empties the token field in pictures that a test takes, but not in those of the Simulator itself.
        // The job waits for the place of that field and then takes this picture.
        let token = app.secureTextFields.firstMatch
        XCTAssertTrue(token.waitForExistence(timeout: 30), "The token field did not appear")
        let place = "\(token.frame.minY / app.frame.height) \(token.frame.maxY / app.frame.height)"
        Thread.sleep(forTimeInterval: 1.5)
        try Data(place.utf8).write(to: folder.appendingPathComponent("token-field.txt"))
        let picture = folder.appendingPathComponent("main-screen.png").path
        for _ in 0..<120 where !FileManager.default.fileExists(atPath: picture) {
            Thread.sleep(forTimeInterval: 0.5)
        }
        XCTAssertTrue(FileManager.default.fileExists(atPath: picture), "The job did not take the picture")
    }

    @MainActor
    func test2Pairing() throws {
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_UNPAIRED"] = "1"
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_PAIRING_CODE"] = try XCTUnwrap(
            ProcessInfo.processInfo.environment["VOICE_FOR_TERMINAL_SCREENSHOT_PAIRING_CODE"]
        )
        app.launch()

        let next = app.buttons["setupFlowNextButton"]
        XCTAssertTrue(next.waitForExistence(timeout: 60), "The setup flow did not open")
        try save("install")
        next.tap()
        XCTAssertTrue(app.buttons["connectionModeSameWiFiButton"].waitForExistence(timeout: 30))
        try save("connection-choice")

        app.buttons["setupFlowSkipButton"].tap()
        let scan = app.buttons["scanPairingCodeButton"]
        XCTAssertTrue(scan.waitForExistence(timeout: 30))
        scan.tap()
        let alert = app.alerts["Pair with Receiver?"]
        XCTAssertTrue(alert.waitForExistence(timeout: 30), "Pairing did not ask for confirmation")
        try save("pairing-question")
        alert.buttons["Cancel"].tap()
    }

    /// The empty Lock Screen for the picture of the round widget. The job switches the Simulator to dark
    /// before, because the widget shows best on a dark wallpaper. The clock is set as for the next test.
    @MainActor
    func test3DarkLockScreen() throws {
        let clock = springboard.staticTexts.matching(NSPredicate(format: "label BEGINSWITH '9:41'")).firstMatch
        let app = try launchPaired()
        XCTAssertTrue(app.buttons["dictateButton"].waitForExistence(timeout: 60))
        lockAndWake()
        clearNotifications()
        unlock(app)

        try waitUntilNineFortyOne()
        lockAndWake()
        XCTAssertTrue(clock.waitForExistence(timeout: 10), "The Lock Screen clock does not show 9:41")
        XCTAssertFalse(notification.exists, "A notification is on the Lock Screen")
        // The script draws the round widget in the row below the clock, with the symbol the app uses.
        let clockBottom = clock.frame.maxY / springboard.frame.height
        try save("lock-screen")
        try Data("\(clockBottom)".utf8).write(to: folder.appendingPathComponent("clock-bottom.txt"))
        let symbol = UIImage(systemName: "mic.fill", withConfiguration: UIImage.SymbolConfiguration(pointSize: 200))
        try XCTUnwrap(symbol?.pngData()).write(to: folder.appendingPathComponent("microphone.png"))
    }

    /// The Lock Screen shows the clock of the Mac, not the time set for the status bar. The job sets that
    /// clock to a few minutes before 9:41 and runs this test on its own, which waits for the minute to start.
    @MainActor
    func test3LockScreen() throws {
        let clock = springboard.staticTexts.matching(NSPredicate(format: "label BEGINSWITH '9:41'")).firstMatch
        // The Live Activity while it records. Its texts are not found one by one, because it is one button.
        let stopButton = springboard.buttons["Stop and send"].firstMatch
        let app = try launchPaired()

        // The first Live Activity is slow, and iOS asks below the first one whether the app may show them, and
        // below the next one whether it may go on. Short Dictations before the minute that counts take care of it.
        for _ in 0..<4 {
            startDictation(in: app)
            lockAndWake()
            XCTAssertTrue(stopButton.waitForExistence(timeout: 60), "The Lock Screen does not show the Live Activity")
            let wasAsked = answerLiveActivityQuestion(timeout: 5)
            clearNotifications()
            unlock(app)
            app.buttons["dictateButton"].tap()
            XCTAssertTrue(
                app.staticTexts["dictationStatusLabel"].waitForNonExistence(timeout: 30),
                "The Dictation did not end"
            )
            if !wasAsked { break }
        }

        try waitUntilNineFortyOne()
        startDictation(in: app)
        lockAndWake()
        let isShown = stopButton.waitForExistence(timeout: 15)
        _ = answerLiveActivityQuestion(timeout: 1)
        try save("lock-screen-recording")
        let showsTime = clock.exists

        print("Lock Screen elements:\n\(springboard.debugDescription)")
        XCTAssertTrue(isShown, "The Lock Screen does not show the Live Activity with its Stop button")
        XCTAssertTrue(showsTime, "The Lock Screen clock does not show 9:41")
        XCTAssertFalse(allowButton.exists, "iOS still asks whether to allow Live Activities")
        XCTAssertFalse(
            springboard.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'allow Live Activities'")).firstMatch.exists,
            "iOS still asks whether to allow Live Activities"
        )
        XCTAssertFalse(notification.exists, "A notification is on the Lock Screen")
    }

    /// A second attempt must not start on a locked Simulator.
    override func tearDown() async throws {
        guard folder.path != "/", name.contains("LockScreen") else { return }
        await MainActor.run { XCUIDevice.shared.press(.home) }
    }

    @MainActor
    private var springboard: XCUIApplication {
        XCUIApplication(bundleIdentifier: "com.apple.springboard")
    }

    @MainActor
    private func startDictation(in app: XCUIApplication) {
        let button = app.buttons["dictateButton"]
        XCTAssertTrue(button.waitForExistence(timeout: 60), "Start Dictation button did not appear")
        button.tap()
        XCTAssertTrue(
            app.staticTexts["dictationStatusLabel"].waitForExistence(timeout: 30),
            "The Dictation did not start"
        )
    }

    @MainActor
    private func launchPaired() throws -> XCUIApplication {
        let clip = try XCTUnwrap(
            Bundle(for: type(of: self)).url(forResource: "sample-dictation", withExtension: "m4a")
        )
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH"] = clip.path
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TOKEN"] = "example-token"
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TRANSCRIPT"] = "Let us move the meeting to Thursday and send the new plan today."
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

    /// Home only wakes a Lock Screen that went dark, so it is pressed twice. The app cannot come to the
    /// front while the Simulator still unlocks.
    @MainActor
    private func unlock(_ app: XCUIApplication) {
        for _ in 0..<2 {
            XCUIDevice.shared.press(.home)
            Thread.sleep(forTimeInterval: 3)
        }
        app.activate()
    }

    /// The first time iOS offers Allow, the next time Always Allow.
    @MainActor
    private var allowButton: XCUIElement {
        springboard.buttons.matching(NSPredicate(format: "label IN {'Allow', 'Always Allow'}")).firstMatch
    }

    /// Returns whether iOS asked.
    @MainActor
    private func answerLiveActivityQuestion(timeout: TimeInterval) -> Bool {
        guard allowButton.waitForExistence(timeout: timeout) else { return false }
        allowButton.tap()
        XCTAssertTrue(allowButton.waitForNonExistence(timeout: 10), "The question about Live Activities stays")
        return true
    }

    /// iOS itself sends one on a new Simulator. Its label starts with the app and how long ago it came.
    @MainActor
    private var notification: XCUIElement {
        springboard.buttons.matching(NSPredicate(format: "label CONTAINS ' ago, ' OR label CONTAINS 'now, '")).firstMatch
    }

    @MainActor
    private func clearNotifications() {
        for _ in 0..<3 {
            guard notification.waitForExistence(timeout: 5) else { return }
            notification.swipeLeft()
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
