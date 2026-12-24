import UIKit
import XCTest

/// Temporary (#146): repeats the tap on the banner, one and two taps in turn, and writes down what happens.
final class DoubleTapProbeUITests: XCTestCase {
    private let env = ProcessInfo.processInfo.environment

    private func posts() -> Int {
        guard let path = env["VOICE_FOR_TERMINAL_SERVER_LOG"],
              let log = try? String(contentsOfFile: path, encoding: .utf8) else { return -1 }
        return log.components(separatedBy: "POST /dictate").count - 1
    }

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

    /// VOICE_FOR_TERMINAL_KINDS names what each round does: single, double, gap (two taps, 0.3 to 3 seconds
    /// apart) or burst (a tap every 0.1 seconds for 3.5 seconds, so one falls into every change of the banner).
    @MainActor
    func testTaps() throws {
        let clip = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "sample-dictation", withExtension: "m4a"))
        let deadline = Date(timeIntervalSince1970: Double(env["VOICE_FOR_TERMINAL_DEADLINE"] ?? "") ?? 0)
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let stopButton = springboard.buttons["Stop and send"].firstMatch
        let allow = springboard.buttons.matching(NSPredicate(format: "label IN {'Allow', 'Always Allow'}")).firstMatch
        let kinds = (env["VOICE_FOR_TERMINAL_KINDS"] ?? "double").components(separatedBy: ",")
        let most = Int(env["VOICE_FOR_TERMINAL_ROUNDS"] ?? "") ?? 1000
        let gaps = [0.3, 0.6, 0.9, 1.1, 1.3, 1.5, 1.7, 1.9, 2.2, 2.6, 3.0]
        var openedRounds = 0
        var round = 0

        while Date() < deadline, round < most {
            round += 1
            let kind = kinds[(round - 1) % kinds.count]
            let gap = gaps[(round - 1) / kinds.count % gaps.count]
            let app = XCUIApplication()
            app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_BASE_URL"] = env["VOICE_FOR_TERMINAL_BASE_URL"]
            app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TOKEN"] = env["VOICE_FOR_TERMINAL_TOKEN"]
            app.launchEnvironment["VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH"] = clip.path
            app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_TIMEOUT"] = "90"
            app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_AUTO_STOP_DELAY"] = "280"
            app.launch()
            let dictate = app.buttons["dictateButton"]
            let status = app.staticTexts["dictationStatusLabel"]
            guard dictate.waitForExistence(timeout: 30) else { print("ROUND \(round) skipped: no app"); continue }
            dictate.tap()
            guard status.waitForExistence(timeout: 30) else { print("ROUND \(round) skipped: no recording"); continue }

            var isShown = false
            for _ in 0..<3 where !isShown {
                XCUIDevice.shared.press(.home)
                springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.005))
                    .press(forDuration: 0.1, thenDragTo: springboard.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.95)))
                isShown = stopButton.waitForExistence(timeout: 10)
            }
            guard isShown else { print("ROUND \(round) skipped: no banner"); continue }
            let frame = stopButton.frame
            let isAsking = allow.exists
            let sentBefore = posts()
            let point = springboard.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: 21, dy: frame.midY))

            let began = Date()
            let place = CGPoint(x: 21, y: frame.midY)
            var way = "public"
            switch kind {
            case "single": point.tap()
            case "gap":
                if touch(place, at: [0, gap]) { way = "exact \(gap)" } else { point.tap(); Thread.sleep(forTimeInterval: gap); point.tap() }
            case "burst":
                if touch(place, at: (0..<35).map { Double($0) * 0.1 }) { way = "exact" } else { stopButton.tap(withNumberOfTaps: 35, numberOfTouches: 1) }
            default: point.doubleTap()
            }
            let tapped = Date()
            var states: [String] = []
            var last = ""
            var didOpen = false
            while Date().timeIntervalSince(tapped) < 5 {
                let now = "app \(app.state.rawValue) springboard \(springboard.state.rawValue)"
                if now != last {
                    states.append(String(format: "%.1f s %@", Date().timeIntervalSince(tapped), now))
                    last = now
                    if app.state == .runningForeground, !didOpen {
                        didOpen = true
                        picture("round-\(round)-opened")
                    }
                }
                Thread.sleep(forTimeInterval: 0.1)
            }
            // A false "foreground" would show the banner or nothing of the app here.
            let seesApp = didOpen ? "app visible \(dictate.exists && dictate.isHittable), banner \(springboard.otherElements["activity-content-view"].exists)" : ""
            if didOpen { picture("round-\(round)-after") }

            app.activate()
            let isStopped = status.waitForNonExistence(timeout: 60)
            let sent = posts() - sentBefore
            if didOpen { openedRounds += 1 }
            print("ROUND \(round) kind \(kind) (\(way)) opened \(didOpen) stopped \(isStopped) sent \(sent) asking \(isAsking) y \(frame.minY) h \(frame.height) began \(began.timeIntervalSince1970) tapped \(tapped.timeIntervalSince1970) states \(states) \(seesApp)")
        }
        XCTAssertEqual(openedRounds, 0, "A tap opened the app")
    }
}
