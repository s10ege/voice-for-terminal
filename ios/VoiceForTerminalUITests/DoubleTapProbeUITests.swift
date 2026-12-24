import UIKit
import XCTest

/// Temporary (#146): repeats the tap on the banner, one and two taps in turn, and writes down what happens.
final class DoubleTapProbeUITests: XCTestCase {
    private let env = ProcessInfo.processInfo.environment

    private func picture(_ name: String) {
        let shot = XCUIScreen.main.screenshot()
        let attachment = XCTAttachment(screenshot: shot)
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
        let size = CGSize(width: 200, height: 200 * shot.image.size.height / shot.image.size.width)
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let small = UIGraphicsImageRenderer(size: size, format: format).jpegData(withCompressionQuality: 0.4) { _ in
            shot.image.draw(in: CGRect(origin: .zero, size: size))
        }
        let text = Array(small.base64EncodedString())
        for start in stride(from: 0, to: text.count, by: 900) {
            print("PICTURE \(name) \(String(text[start..<min(start + 900, text.count)]))")
        }
    }

    @MainActor
    private func startRecording(baseURL: String?) throws -> XCUIApplication {
        let clip = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "sample-dictation", withExtension: "m4a"))
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_BASE_URL"] = baseURL
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TOKEN"] = env["VOICE_FOR_TERMINAL_TOKEN"]
        app.launchEnvironment["VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH"] = clip.path
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TIMEOUT"] = "90"
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_AUTO_STOP_DELAY"] = "900"
        app.launch()
        XCTAssertTrue(app.buttons["dictateButton"].waitForExistence(timeout: 30))
        app.buttons["dictateButton"].tap()
        XCTAssertTrue(app.staticTexts["dictationStatusLabel"].waitForExistence(timeout: 30))
        return app
    }

    @MainActor
    private func watch(_ app: XCUIApplication, _ name: String, seconds: TimeInterval) {
        let began = Date()
        var last = ""
        while Date().timeIntervalSince(began) < seconds {
            let now = "\(app.state.rawValue)"
            if now != last {
                print(String(format: "OBSERVE %@: %.1f s app state %@", name, Date().timeIntervalSince(began), now))
                last = now
            }
            Thread.sleep(forTimeInterval: 0.1)
        }
        if app.state == .runningForeground { picture(name) }
    }

    @MainActor
    private func pullDown(_ springboard: XCUIApplication) {
        springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.005))
            .press(forDuration: 0.1, thenDragTo: springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.95)))
    }

    /// The order of the old test: Home once, Notification Center at once. No tap on the banner at all.
    @MainActor
    func testObserveTheHomeButton() throws {
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let app = try startRecording(baseURL: env["VOICE_FOR_TERMINAL_BASE_URL"])
        print("OBSERVE begin \(Date().timeIntervalSince1970)")
        XCUIDevice.shared.press(.home)
        print("OBSERVE home returned: app state \(app.state.rawValue)")
        pullDown(springboard)
        watch(app, "covered", seconds: 12)
        print("OBSERVE end \(Date().timeIntervalSince1970) banner \(springboard.buttons["Stop and send"].exists)")
        XCUIDevice.shared.press(.home)
        watch(app, "second-home", seconds: 5)
    }

    /// The Failed banner has no button, so a tap opens the app. The same question must notice it.
    @MainActor
    func testControlATapThatOpensTheAppIsNoticed() throws {
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let app = try startRecording(baseURL: "http://localhost:1")
        for _ in 0..<3 {
            XCUIDevice.shared.press(.home)
            if app.wait(for: .runningBackground, timeout: 10) { break }
        }
        pullDown(springboard)
        let stop = springboard.buttons["Stop and send"].firstMatch
        XCTAssertTrue(stop.waitForExistence(timeout: 20))
        let point = springboard.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: 21, dy: stop.frame.midY))
        point.tap()
        let failed = springboard.staticTexts["Dictation Failed"].firstMatch
        XCTAssertTrue(failed.waitForExistence(timeout: 60), "No failed banner")
        XCTAssertNotEqual(app.state, .runningForeground)
        let edge = springboard.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: 21, dy: failed.frame.midY))
        edge.tap()
        let isNoticed = app.wait(for: .runningForeground, timeout: 5)
        print("CONTROL noticed \(isNoticed)")
        XCTAssertTrue(isNoticed, "The tap that opens the app was not noticed")
    }
}
