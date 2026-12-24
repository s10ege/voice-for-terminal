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
        _ = springboard.buttons["Stop and send"].waitForExistence(timeout: 10)
        print("OBSERVE covered: app state \(app.state.rawValue)")
        if app.state == .runningForeground {
            picture("covered")
            print("OBSERVE behind within 10 s: \(app.wait(for: .runningBackground, timeout: 10))")
            picture("covered-10-s")
        }
        print("OBSERVE end \(Date().timeIntervalSince1970) banner \(springboard.buttons["Stop and send"].exists)")
        XCUIDevice.shared.press(.home)
        print("OBSERVE second home: behind \(app.wait(for: .runningBackground, timeout: 10))")
    }

    /// The Failed banner has no button, so a tap opens the app. The same question must notice it.
    @MainActor
    func testControlATapThatOpensTheAppIsNoticed() throws {
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let look = XCUIApplication()
        look.launch()
        XCTAssertTrue(look.buttons["dictateButton"].waitForExistence(timeout: 30))
        for _ in 0..<4 where !look.staticTexts["Allowed"].exists && !look.buttons["Allow"].exists { look.swipeUp(velocity: .slow) }
        print("CONTROL microphone allowed \(look.staticTexts["Allowed"].exists), button Allow \(look.buttons["Allow"].exists)")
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

    /// Several taps at exact times, which XCTest has no public call for. False when this Xcode does not know it.
    private func touch(_ point: CGPoint, at offsets: [TimeInterval]) -> Bool {
        guard let pathClass = NSClassFromString("XCPointerEventPath"),
              let recordClass = NSClassFromString("XCSynthesizedEventRecord"),
              let record = (recordClass.alloc() as! NSObject)
                  .perform(NSSelectorFromString("initWithName:"), with: "Taps")?.takeUnretainedValue() as? NSObject
        else { return false }
        typealias Start = @convention(c) (NSObject, Selector, CGPoint, TimeInterval) -> NSObject
        typealias Lift = @convention(c) (NSObject, Selector, TimeInterval) -> Void
        typealias Send = @convention(c) (NSObject, Selector, UnsafeMutableRawPointer?) -> Bool
        let start = NSSelectorFromString("initForTouchAtPoint:offset:")
        let lift = NSSelectorFromString("liftUpAtOffset:")
        let send = NSSelectorFromString("synthesizeWithError:")
        guard record.responds(to: send) else { return false }
        for offset in offsets {
            let new = pathClass.alloc() as! NSObject
            guard new.responds(to: start), new.responds(to: lift) else { return false }
            let path = unsafeBitCast(new.method(for: start), to: Start.self)(new, start, point, offset)
            unsafeBitCast(path.method(for: lift), to: Lift.self)(path, lift, offset + 0.05)
            record.perform(NSSelectorFromString("addPointerEventPath:"), with: path)
        }
        return unsafeBitCast(record.method(for: send), to: Send.self)(record, send, nil)
    }

    private func posts() -> Int {
        guard let path = env["VOICE_FOR_TERMINAL_SERVER_LOG"],
              let log = try? String(contentsOfFile: path, encoding: .utf8) else { return -1 }
        return log.components(separatedBy: "POST /dictate").count - 1
    }

    /// 35 taps in 3.5 seconds, then up to 120 seconds for the text to arrive, and 10 more for a second one.
    @MainActor
    func testBurst() throws {
        continueAfterFailure = true
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let deadline = Date(timeIntervalSince1970: Double(env["VOICE_FOR_TERMINAL_DEADLINE"] ?? "") ?? 0)
        var round = 0
        var counts = (rounds: 0, once: 0, never: 0, more: 0, opened: 0)
        while Date() < deadline {
            round += 1
            let app = try startRecording(baseURL: env["VOICE_FOR_TERMINAL_BASE_URL"])
            for _ in 0..<3 {
                XCUIDevice.shared.press(.home)
                if app.wait(for: .runningBackground, timeout: 10) { break }
            }
            pullDown(springboard)
            let stop = springboard.buttons["Stop and send"].firstMatch
            guard stop.waitForExistence(timeout: 20) else { print("BURST \(round) skipped: no banner"); continue }
            let before = app.state.rawValue
            let point = CGPoint(x: 21, y: stop.frame.midY)
            let sentBefore = posts()
            let began = Date()
            let isExact = touch(point, at: (0..<35).map { Double($0) * 0.1 })
            let took = Date().timeIntervalSince(began)
            let didOpen = app.wait(for: .runningForeground, timeout: 5)
            if didOpen { picture("burst-\(round)") }
            app.activate()
            let status = app.staticTexts["dictationStatusLabel"]
            let result = app.staticTexts["lastDictationText"]
            var gone = "never", posted = "never", text = "", swipes = 0
            var last = Date().addingTimeInterval(120)
            while Date() < last {
                let time = String(format: "%.1f s", Date().timeIntervalSince(began))
                if gone == "never", !status.exists { gone = time }
                if posted == "never", posts() > sentBefore { posted = time }
                if text.isEmpty, result.exists { text = "\(time) \(result.label)" }
                if gone != "never", text.isEmpty, swipes < 3 { app.swipeUp(velocity: .slow); swipes += 1 }
                if posted != "never", !text.isEmpty { break }
                Thread.sleep(forTimeInterval: 0.3)
            }
            last = Date().addingTimeInterval(10)
            while Date() < last { Thread.sleep(forTimeInterval: 1) }
            let sent = posts() - sentBefore
            counts.rounds += 1
            if sent == 1 { counts.once += 1 } else if sent == 0 { counts.never += 1 } else { counts.more += 1 }
            if didOpen { counts.opened += 1 }
            let unsent = app.buttons["Send Again"].exists
            print("BURST \(round) exact \(isExact) taps took \(took) s, state before \(before), opened \(didOpen), status gone \(gone), POST \(posted), sent \(sent), result [\(text)], Send Again \(unsent)")
            if sent != 1 { picture("burst-\(round)-not-once") }
        }
        print("COUNT burst: \(counts)")
        XCTAssertEqual(counts.once, counts.rounds, "A Dictation was lost or sent twice")
        XCTAssertEqual(counts.opened, 0)
    }
}
