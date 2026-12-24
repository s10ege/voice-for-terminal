import XCTest

/// Temporary, for ticket 137: repeats the Live Activity steps and an unpaired launch after them.
final class LaunchProbeUITests: XCTestCase {
    private func note(_ message: String) {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd HH:mm:ss.SSS"
        let line = "\(formatter.string(from: Date())) TEST \(message)\n"
        print("PROBE \(line)", terminator: "")
        let descriptor = open("/tmp/vft137/app.log", O_WRONLY | O_CREAT | O_APPEND, 0o644)
        guard descriptor >= 0 else { return }
        _ = line.withCString { write(descriptor, $0, strlen($0)) }
        close(descriptor)
    }

    @MainActor
    func testUnpairedLaunchAfterTheLiveActivity() throws {
        let clipURL = try XCTUnwrap(
            Bundle(for: type(of: self)).url(forResource: "sample-dictation", withExtension: "m4a")
        )
        let env = ProcessInfo.processInfo.environment
        let early = env["VFT_EARLY"] == "1"
        let minutes = env["VFT_MINUTES"].flatMap(Double.init) ?? 30
        let deadline = Date().addingTimeInterval(minutes * 60)
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        var cycle = 0
        while Date() < deadline {
            cycle += 1
            let paired = XCUIApplication()
            paired.launchEnvironment["VFT_CYCLE"] = "\(cycle)-paired"
            paired.launchEnvironment["VOICE_FOR_TERMINAL_TEST_BASE_URL"] = env["VOICE_FOR_TERMINAL_BASE_URL"] ?? "http://localhost:8765"
            paired.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TOKEN"] = env["VOICE_FOR_TERMINAL_TOKEN"] ?? "token"
            paired.launchEnvironment["VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH"] = clipURL.path
            paired.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TIMEOUT"] = "90"
            paired.launchEnvironment["VOICE_FOR_TERMINAL_TEST_AUTO_STOP_DELAY"] = "280"
            note("cycle \(cycle) paired launch")
            paired.launch()
            let dictateButton = paired.buttons["dictateButton"]
            guard dictateButton.waitForExistence(timeout: 15) else { note("cycle \(cycle) no dictate button"); continue }
            dictateButton.tap()
            let status = paired.staticTexts["dictationStatusLabel"]
            guard status.waitForExistence(timeout: 15) else { note("cycle \(cycle) no recording"); continue }
            XCUIDevice.shared.press(.home)
            let stopButton = springboard.buttons["Stop and send"].firstMatch
            springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.03)).press(forDuration: 1.5)
            _ = stopButton.waitForExistence(timeout: 5)
            let banner = springboard.descendants(matching: .any)
                .matching(NSPredicate(format: "label CONTAINS %@", "Auto-stops after ~10s")).firstMatch
            var isShown = false
            for _ in 0..<3 where !isShown {
                XCUIDevice.shared.press(.home)
                springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.005))
                    .press(forDuration: 0.1, thenDragTo: springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.95)))
                isShown = banner.waitForExistence(timeout: 10)
            }
            if isShown, stopButton.exists { stopButton.tap() }
            note("cycle \(cycle) stop tapped=\(isShown)")
            if !early {
                paired.activate()
                _ = status.waitForNonExistence(timeout: 95)
                Thread.sleep(forTimeInterval: Double(cycle % 6))
            }

            let app = XCUIApplication()
            app.launchEnvironment["VFT_CYCLE"] = "\(cycle)-unpaired"
            app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_UNPAIRED"] = "1"
            note("cycle \(cycle) unpaired launch")
            app.launch()
            note("cycle \(cycle) launch returned")
            let isOpen = app.buttons["setupFlowSkipButton"].waitForExistence(timeout: 15)
            let url = app.textFields.firstMatch.exists ? String(describing: app.textFields.firstMatch.value ?? "") : "none"
            note("cycle \(cycle) RESULT \(isOpen ? "OK" : "FAULT") url=\(url)")
        }
        note("cycles \(cycle) done")
    }
}
