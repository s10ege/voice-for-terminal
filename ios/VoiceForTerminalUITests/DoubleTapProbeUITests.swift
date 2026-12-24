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

    @MainActor
    func testOneAndTwoTapsInTurn() throws {
        let clip = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "sample-dictation", withExtension: "m4a"))
        let deadline = Date(timeIntervalSince1970: Double(env["VOICE_FOR_TERMINAL_DEADLINE"] ?? "") ?? 0)
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let stopButton = springboard.buttons["Stop and send"].firstMatch
        let allow = springboard.buttons.matching(NSPredicate(format: "label IN {'Allow', 'Always Allow'}")).firstMatch
        var counts: [Int: (rounds: Int, opened: Int, notStopped: Int, notSent: Int)] = [1: (0, 0, 0, 0), 2: (0, 0, 0, 0)]
        var round = 0

        while Date() < deadline {
            round += 1
            let taps = round % 2 == 1 ? 1 : 2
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
            if taps == 1 { point.tap() } else { point.doubleTap() }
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
            if didOpen || round <= 2 { picture("round-\(round)-after") }

            app.activate()
            let isStopped = status.waitForNonExistence(timeout: 60)
            let sent = posts() - sentBefore
            counts[taps]!.rounds += 1
            if didOpen { counts[taps]!.opened += 1 }
            if !isStopped { counts[taps]!.notStopped += 1 }
            if sent != 1 { counts[taps]!.notSent += 1 }
            print("ROUND \(round) taps \(taps) opened \(didOpen) stopped \(isStopped) sent \(sent) asking \(isAsking) y \(frame.minY) h \(frame.height) began \(began.timeIntervalSince1970) tapped \(tapped.timeIntervalSince1970) states \(states) \(seesApp)")
        }
        for taps in [1, 2] {
            let count = counts[taps]!
            print("COUNT taps \(taps): \(count.rounds) rounds, opened \(count.opened), not stopped \(count.notStopped), not sent once \(count.notSent)")
        }
        XCTAssertEqual(counts[1]!.opened + counts[2]!.opened, 0, "A tap opened the app")
        XCTAssertGreaterThan(counts[2]!.rounds, 10, "Too few rounds")
    }
}
