import XCTest

final class SetupFlowUITests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
    }

    private func attachScreenshot(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    @MainActor
    func testUnpairedLaunchShowsInstallCommandThenPairingAndSkipReachesSettings() throws {
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_UNPAIRED"] = "1"
        app.launch()

        let command = app.staticTexts["installCommandText"]
        XCTAssertTrue(command.waitForExistence(timeout: 15), "Install command step did not open at launch")
        XCTAssertTrue(command.label.contains("install.sh"), "Expected the macOS command first, got: \(command.label)")
        attachScreenshot("1-install-macos")

        let systems = app.segmentedControls["computerSystemPicker"]
        systems.buttons["Windows"].tap()
        XCTAssertTrue(command.label.contains("install.ps1"), "Expected the Windows command, got: \(command.label)")
        attachScreenshot("2-install-windows")

        systems.buttons["Linux"].tap()
        XCTAssertTrue(command.label.contains("install.sh"), "Expected the Linux command, got: \(command.label)")
        XCTAssertTrue(app.buttons["shareInstallCommandButton"].exists, "Share button is missing")

        app.buttons["copyInstallCommandButton"].tap()
        XCTAssertTrue(app.buttons["Copied"].waitForExistence(timeout: 5), "Copy did not confirm")
        attachScreenshot("3-install-linux-copied")

        app.buttons["setupFlowNextButton"].tap()
        XCTAssertTrue(app.buttons["setupFlowScanButton"].waitForExistence(timeout: 5), "Pairing step did not open")
        attachScreenshot("4-pairing-step")

        app.buttons["setupFlowSkipButton"].tap()
        XCTAssertTrue(
            app.buttons["scanPairingCodeButton"].waitForExistence(timeout: 5),
            "Skip did not reach Settings"
        )
        attachScreenshot("5-settings-after-skip")
    }

    @MainActor
    func testSetupGuideShowsInstallCommandBeforePairing() throws {
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_UNPAIRED"] = "1"
        app.launch()

        XCTAssertTrue(app.buttons["setupFlowSkipButton"].waitForExistence(timeout: 15))
        app.buttons["setupFlowSkipButton"].tap()

        let link = app.descendants(matching: .any)["setupGuideLink"]
        for _ in 0..<8 where !link.isHittable {
            app.swipeUp()
        }
        XCTAssertTrue(link.waitForExistence(timeout: 5), "Setup Guide link not found")
        link.tap()

        XCTAssertTrue(app.staticTexts["installCommandText"].waitForExistence(timeout: 5))
        attachScreenshot("6-setup-guide")
    }
}
