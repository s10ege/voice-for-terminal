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

    private func scrollUntilVisible(_ element: XCUIElement, in app: XCUIApplication, maxSwipes: Int = 8) {
        for _ in 0..<maxSwipes where !element.isHittable {
            app.swipeUp()
        }
    }

    private func scrollUpUntilVisible(_ element: XCUIElement, in app: XCUIApplication, maxSwipes: Int = 8) {
        for _ in 0..<maxSwipes where !element.isHittable {
            app.swipeDown()
        }
    }

    @MainActor
    func testUnpairedLaunchWalksThroughInstallAndBothConnectionChoicesThenSkipReachesSettings() throws {
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_UNPAIRED"] = "1"
        app.launch()

        let command = app.staticTexts["installCommandText"]
        XCTAssertTrue(command.waitForExistence(timeout: 15), "Install command step did not open at launch")
        XCTAssertTrue(command.label.contains("install.sh"), "Expected the macOS command first, got: \(command.label)")
        attachScreenshot("1-setup-step1-install-macos")

        let systems = app.segmentedControls["computerSystemPicker"]
        systems.buttons["Windows"].tap()
        XCTAssertTrue(command.label.contains("install.ps1"), "Expected the Windows command, got: \(command.label)")

        systems.buttons["Linux"].tap()
        XCTAssertTrue(command.label.contains("install.sh"), "Expected the Linux command, got: \(command.label)")
        XCTAssertTrue(app.buttons["shareInstallCommandButton"].exists, "Share button is missing")

        app.buttons["copyInstallCommandButton"].tap()
        XCTAssertTrue(app.buttons["Copied"].waitForExistence(timeout: 5), "Copy did not confirm")

        app.buttons["setupFlowNextButton"].tap()

        let sameWiFiButton = app.buttons["connectionModeSameWiFiButton"]
        let anywhereButton = app.buttons["connectionModeAnywhereButton"]
        XCTAssertTrue(sameWiFiButton.waitForExistence(timeout: 5), "Same Wi-Fi choice did not appear")
        XCTAssertTrue(anywhereButton.exists, "Anywhere (needs Tailscale) choice did not appear")
        XCTAssertTrue(sameWiFiButton.isSelected, "Same Wi-Fi should be preselected")
        XCTAssertFalse(anywhereButton.isSelected, "Anywhere should not be preselected")
        XCTAssertTrue(app.staticTexts["sameWiFiStep1"].waitForExistence(timeout: 5), "Same Wi-Fi steps did not appear")
        XCTAssertFalse(app.staticTexts["tailscaleStep1"].exists, "Tailscale steps should stay hidden for Same Wi-Fi")
        let scanButton = app.buttons["setupFlowScanButton"]
        scrollUntilVisible(scanButton, in: app, maxSwipes: 3)
        XCTAssertTrue(scanButton.exists, "Scan Pairing Code button did not appear")
        scrollUpUntilVisible(sameWiFiButton, in: app, maxSwipes: 3)
        attachScreenshot("2-setup-step2-same-wifi")

        anywhereButton.tap()
        let tailscaleStep1 = app.staticTexts["tailscaleStep1"]
        XCTAssertTrue(tailscaleStep1.waitForExistence(timeout: 5), "Tailscale walkthrough did not appear")
        XCTAssertTrue(anywhereButton.isSelected, "Anywhere choice did not become selected")
        XCTAssertFalse(app.staticTexts["sameWiFiStep1"].exists, "Same Wi-Fi steps should be replaced by Tailscale walkthrough")
        attachScreenshot("3-setup-step2-anywhere-linux-top")

        let tailscaleStep3 = app.staticTexts["tailscaleStep3"]
        scrollUntilVisible(tailscaleStep3, in: app, maxSwipes: 4)
        XCTAssertTrue(tailscaleStep3.exists, "Tailscale step 3 did not appear")
        XCTAssertTrue(tailscaleStep3.label.contains("install command"), "Expected installer rerun step, got: \(tailscaleStep3.label)")
        let tailscaleStep4 = app.staticTexts["tailscaleStep4"]
        scrollUntilVisible(tailscaleStep4, in: app, maxSwipes: 4)
        XCTAssertTrue(tailscaleStep4.exists, "Tailscale step 4 did not appear")
        scrollUntilVisible(scanButton, in: app, maxSwipes: 4)
        XCTAssertTrue(scanButton.exists, "Scan Pairing Code button missing under Tailscale walkthrough")
        attachScreenshot("4-setup-step2-anywhere-linux-bottom")

        let backButton = app.buttons["setupFlowBackButton"]
        scrollUntilVisible(backButton, in: app, maxSwipes: 4)
        backButton.tap()
        XCTAssertTrue(systems.waitForExistence(timeout: 5), "Did not return to Step 1")
        systems.buttons["Windows"].tap()
        app.buttons["setupFlowNextButton"].tap()
        scrollUntilVisible(tailscaleStep3, in: app, maxSwipes: 4)
        XCTAssertTrue(
            tailscaleStep3.label.contains("tailscale serve --bg http://127.0.0.1:8765"),
            "Expected Windows tailscale serve command, got: \(tailscaleStep3.label)"
        )
        XCTAssertFalse(
            tailscaleStep3.label.localizedCaseInsensitiveContains("administrator"),
            "Windows proxy target does not require administrator, got: \(tailscaleStep3.label)"
        )
        attachScreenshot("5-setup-step2-anywhere-windows")

        app.buttons["setupFlowSkipButton"].tap()
        XCTAssertTrue(
            app.buttons["scanPairingCodeButton"].waitForExistence(timeout: 5),
            "Skip did not reach Settings"
        )
    }

    @MainActor
    func testSetupGuideShowsBothConnectionChoicesAndTailscaleWalkthrough() throws {
        let app = XCUIApplication()
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_UNPAIRED"] = "1"
        app.launch()

        XCTAssertTrue(app.buttons["setupFlowSkipButton"].waitForExistence(timeout: 15))
        app.buttons["setupFlowSkipButton"].tap()

        let link = app.descendants(matching: .any)["setupGuideLink"]
        scrollUntilVisible(link, in: app)
        XCTAssertTrue(link.waitForExistence(timeout: 5), "Setup Guide link not found")
        link.tap()

        XCTAssertTrue(app.staticTexts["installCommandText"].waitForExistence(timeout: 5))
        let sameWiFiButton = app.buttons["connectionModeSameWiFiButton"]
        scrollUntilVisible(sameWiFiButton, in: app)
        XCTAssertTrue(sameWiFiButton.isSelected, "Setup Guide should preselect Same Wi-Fi")
        let sameWiFiStep1 = app.staticTexts["sameWiFiStep1"]
        scrollUntilVisible(sameWiFiStep1, in: app)
        XCTAssertTrue(sameWiFiStep1.exists, "Setup Guide should show Same Wi-Fi steps by default")
        XCTAssertFalse(app.staticTexts["tailscaleStep1"].exists, "Tailscale steps should be hidden until Anywhere is chosen")
        attachScreenshot("6-setup-guide-same-wifi")

        let anywhereButton = app.buttons["connectionModeAnywhereButton"]
        scrollUpUntilVisible(anywhereButton, in: app)
        anywhereButton.tap()
        let tailscaleStep1 = app.staticTexts["tailscaleStep1"]
        scrollUntilVisible(tailscaleStep1, in: app)
        XCTAssertTrue(tailscaleStep1.waitForExistence(timeout: 5), "Setup Guide did not show Tailscale walkthrough")
        attachScreenshot("7-setup-guide-anywhere")
    }
}
