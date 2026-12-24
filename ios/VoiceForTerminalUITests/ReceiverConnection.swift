import XCTest

extension XCTestCase {
    /// Launches the app and makes sure that this launch is on screen. iOS can put an app there that it started
    /// itself, without the settings of the test: that one uses the real microphone and asks for it. The mark
    /// is a number of slashes at the end of the address, which the app shows and leaves out when it connects.
    @MainActor
    func launch(_ app: XCUIApplication, receiver baseURL: String) {
        let address = app.textFields.firstMatch
        for attempt in 1...3 {
            let marked = baseURL + String(repeating: "/", count: Int.random(in: 1...100))
            app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_BASE_URL"] = marked
            app.launch()
            if address.waitForExistence(timeout: 30) {
                let isMarked = NSPredicate(format: "value == %@", marked)
                let shown = XCTNSPredicateExpectation(predicate: isMarked, object: address)
                if XCTWaiter.wait(for: [shown], timeout: 15) == .completed { return }
            }
            print("Launch \(attempt) is not on screen: \(address.exists ? "\(address.value ?? "")" : "no address")")
        }
        XCTFail("The app on screen was not started with the settings of the test")
    }

    /// Taps Test Connection until the app shows Connected.
    @MainActor
    func connectToReceiver(in app: XCUIApplication) {
        let testConnectionButton = app.buttons["testConnectionButton"]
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
    }
}
