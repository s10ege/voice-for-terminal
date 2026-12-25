import UIKit
import XCTest

/// Temporary (#117): taps the banner at different places on iOS 27 and writes down whether the Dictation stopped.
final class TapProbeUITests: XCTestCase {
    private let env = ProcessInfo.processInfo.environment

    private func posts() -> Int {
        guard let path = env["VOICE_FOR_TERMINAL_SERVER_LOG"],
              let log = try? String(contentsOfFile: path, encoding: .utf8) else { return -1 }
        return log.components(separatedBy: "POST /dictate").count - 1
    }

    private func picture(_ name: String) {
        let shot = XCUIScreen.main.screenshot().image
        let size = CGSize(width: 200, height: 200 * shot.size.height / shot.size.width)
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let small = UIGraphicsImageRenderer(size: size, format: format).jpegData(withCompressionQuality: 0.4) { _ in
            shot.draw(in: CGRect(origin: .zero, size: size))
        }
        let text = Array(small.base64EncodedString())
        for start in stride(from: 0, to: text.count, by: 900) {
            print("PICTURE \(name) \(String(text[start..<min(start + 900, text.count)]))")
        }
    }

    /// Whether the Receiver got the Clip within the time. XCTest itself waits, so it hears of new states.
    @MainActor
    private func arrives(after count: Int, seconds: TimeInterval) -> Bool {
        let arrived = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in self.posts() > count }, object: nil)
        return XCTWaiter.wait(for: [arrived], timeout: seconds) == .completed
    }

    @MainActor
    func testTaps() throws {
        continueAfterFailure = true
        let clip = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "sample-dictation", withExtension: "m4a"))
        let deadline = Date(timeIntervalSince1970: Double(env["VOICE_FOR_TERMINAL_DEADLINE"] ?? "") ?? 0)
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        for (index, kind) in (env["VOICE_FOR_TERMINAL_KINDS"] ?? "edge-2").components(separatedBy: ",").enumerated() {
            guard Date() < deadline else { break }
            let app = XCUIApplication()
            app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TOKEN"] = env["VOICE_FOR_TERMINAL_TOKEN"]
            app.launchEnvironment["VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH"] = clip.path
            app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TIMEOUT"] = "90"
            app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_AUTO_STOP_DELAY"] = "900"
            launch(app, receiver: env["VOICE_FOR_TERMINAL_BASE_URL"] ?? "http://localhost:8765")
            if index == 0 { connectToReceiver(in: app) }
            app.buttons["dictateButton"].tap()
            guard app.staticTexts["dictationStatusLabel"].waitForExistence(timeout: 20) else { print("TAP \(index) skipped: no recording"); continue }
            let stop = springboard.buttons["Stop and send"].firstMatch
            for _ in 0..<3 where !stop.exists {
                XCUIDevice.shared.press(.home)
                _ = app.wait(for: .runningBackground, timeout: 10)
                springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.005))
                    .press(forDuration: 0.1, thenDragTo: springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.95)))
                _ = stop.waitForExistence(timeout: 10)
            }
            guard stop.exists else { print("TAP \(index) skipped: no banner"); continue }
            let frame = stop.frame
            let x = kind.hasPrefix("edge") ? 21 : kind.hasPrefix("stop") ? frame.maxX - 48 : frame.midX
            let point = springboard.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: x, dy: frame.midY))
            let asks = springboard.buttons.matching(NSPredicate(format: "label IN {'Allow', 'Always Allow'}")).firstMatch.exists
            let count = posts()
            let began = Date()
            if kind.hasSuffix("2") { point.doubleTap() } else { point.tap() }
            let didOpen = app.wait(for: .runningForeground, timeout: 3)
            let still = stop.exists
            // The button goes away as soon as the banner says Sending.
            let reacts = stop.waitForNonExistence(timeout: 10)
            var arrived = false, second = "not needed", inApp = "not needed"
            if reacts { arrived = arrives(after: count, seconds: 60) }
            if !arrived {
                picture("not-stopped-\(index)-\(kind)")
                if stop.exists {
                    let time = Date().timeIntervalSince1970
                    point.tap()
                    let isGone = stop.waitForNonExistence(timeout: 15)
                    let isSent = isGone && arrives(after: count, seconds: 60)
                    second = "at \(time) banner gone \(isGone) sent \(isSent)"
                }
                if posts() == count {
                    app.activate()
                    let button = app.buttons["dictateButton"]
                    _ = button.waitForExistence(timeout: 15)
                    let label = button.label
                    button.tap()
                    inApp = "button \(label), sent \(arrives(after: count, seconds: 60))"
                }
            }
            print("TAP \(index) \(kind) stopped \(reacts && arrived) reacts \(reacts) sent \(arrived) opened \(didOpen) recording after 3 s \(still) second tap [\(second)] in the app [\(inApp)] asks \(asks) x \(x) frame \(frame) began \(began.timeIntervalSince1970) iOS \(UIDevice.current.systemVersion)")
            // Later banners without the question of iOS, when asked for.
            if env["VOICE_FOR_TERMINAL_ANSWER"] == "1", asks, index >= 2 {
                print("ANSWER after tap \(index)")
                app.launch()
                app.buttons["dictateButton"].tap()
                _ = app.staticTexts["dictationStatusLabel"].waitForExistence(timeout: 20)
                XCUIDevice.shared.press(.home)
                _ = app.wait(for: .runningBackground, timeout: 10)
                springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.005))
                    .press(forDuration: 0.1, thenDragTo: springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.95)))
                let allow = springboard.buttons.matching(NSPredicate(format: "label IN {'Allow', 'Always Allow'}")).firstMatch
                if allow.waitForExistence(timeout: 10) { allow.tap() }
            }
        }
    }
}
