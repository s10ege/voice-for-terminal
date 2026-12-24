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

    // After the Live Activity test, the app on screen was once still paired, as if it had not started with
    // this test's environment. Only a filled Receiver address leads to another launch: an unpaired app that
    // does not open the setup flow fails after the first one. The screenshot shows that it happened again.
    @MainActor
    private func launchUnpaired(_ app: XCUIApplication) {
        app.launchEnvironment["VOICE_FOR_TERMINAL_TEST_UNPAIRED"] = "1"
        let skipButton = app.buttons["setupFlowSkipButton"]
        let address = app.textFields.firstMatch
        for attempt in 1...3 {
            app.launch()
            if skipButton.waitForExistence(timeout: 15) { return }
            guard address.exists, (address.value as? String)?.hasPrefix("http") == true else { break }
            attachScreenshot("0-unpaired-launch-\(attempt)-was-paired")
        }
        XCTFail("The setup flow did not open in an unpaired launch")
    }

    private func checkTailscaleShare(in app: XCUIApplication) {
        let sheet = app.otherElements["ActivityListView"]
        // The first share sheet on a cold Simulator can stall the app for longer than 5 seconds.
        XCTAssertTrue(sheet.waitForExistence(timeout: 30), "Tailscale Share did not open")
        let caption = sheet.descendants(matching: .any)["LP.CaptionBar.BottomCaption"]
        // The sheet can appear before its preview finishes loading on a cold Simulator.
        XCTAssertTrue(caption.waitForExistence(timeout: 30), "Tailscale Share caption did not appear")
        XCTAssertEqual(
            caption.label,
            "tailscale serve --bg http://127.0.0.1:8765"
        )
        let copyAction = sheet.cells["Copy"]
        XCTAssertTrue(copyAction.waitForExistence(timeout: 5), "Tailscale Share Copy action did not appear")
        copyAction.tap()
        XCTAssertTrue(sheet.waitForNonExistence(timeout: 5), "Tailscale Share did not dismiss")
    }

    // A row peeking past a screen edge is already hittable, but tapping that sliver can hit the
    // home indicator or navigation bar instead, so both helpers scroll until the row is clear of them.
    // Swipes are slow because a default one moves almost a full screen and can carry a small row past
    // the visible part of the list, where scrolling on in the same direction never finds it again.
    private func scrollUntilVisible(_ element: XCUIElement, in app: XCUIApplication) {
        let homeIndicatorHeight: CGFloat = 34
        let bottom = app.frame.maxY - homeIndicatorHeight
        for _ in 0..<20 where !(element.isHittable && element.frame.maxY <= bottom) {
            app.swipeUp(velocity: .slow)
        }
    }

    private func scrollUpUntilVisible(_ element: XCUIElement, in app: XCUIApplication) {
        let top = app.navigationBars.firstMatch.frame.maxY
        for _ in 0..<20 where !(element.isHittable && element.frame.minY >= top) {
            app.swipeDown(velocity: .slow)
        }
    }

    @MainActor
    func testUnpairedLaunchWalksThroughInstallAndBothConnectionChoicesThenSkipReachesSettings() throws {
        let app = XCUIApplication()
        launchUnpaired(app)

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
        let tailscaleSystems = app.segmentedControls["tailscaleComputerSystemPicker"]
        XCTAssertFalse(tailscaleSystems.exists, "Same Wi-Fi should not show a computer choice")
        let scanButton = app.buttons["setupFlowScanButton"]
        scrollUntilVisible(scanButton, in: app)
        XCTAssertTrue(scanButton.exists, "Scan Pairing Code button did not appear")
        let pairingCodeHint = app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'voice-qr'")).firstMatch
        scrollUntilVisible(pairingCodeHint, in: app)
        XCTAssertTrue(pairingCodeHint.isHittable, "The pairing step does not name the voice-qr command")
        scrollUpUntilVisible(sameWiFiButton, in: app)
        attachScreenshot("2-setup-step2-same-wifi")

        anywhereButton.tap()
        let tailscaleStep1 = app.staticTexts["tailscaleStep1"]
        XCTAssertTrue(tailscaleStep1.waitForExistence(timeout: 5), "Tailscale walkthrough did not appear")
        XCTAssertTrue(anywhereButton.isSelected, "Anywhere choice did not become selected")
        XCTAssertFalse(app.staticTexts["sameWiFiStep1"].exists, "Same Wi-Fi steps should be replaced by Tailscale walkthrough")
        XCTAssertTrue(tailscaleSystems.isHittable, "Computer choice should show above the Tailscale steps")
        XCTAssertLessThanOrEqual(tailscaleSystems.frame.maxY, tailscaleStep1.frame.minY)
        XCTAssertTrue(tailscaleSystems.buttons["Linux"].isSelected, "Step 2 should start with the computer from step 1")
        attachScreenshot("3-setup-step2-anywhere-linux-top")

        let tailscaleStep3 = app.staticTexts["tailscaleStep3"]
        scrollUntilVisible(tailscaleStep3, in: app)
        XCTAssertTrue(tailscaleStep3.exists, "Tailscale step 3 did not appear")
        XCTAssertTrue(tailscaleStep3.label.contains("install command"), "Expected installer rerun step, got: \(tailscaleStep3.label)")
        let tailscaleStep4 = app.staticTexts["tailscaleStep4"]
        scrollUntilVisible(tailscaleStep4, in: app)
        XCTAssertTrue(tailscaleStep4.exists, "Tailscale step 4 did not appear")
        scrollUntilVisible(scanButton, in: app)
        XCTAssertTrue(scanButton.exists, "Scan Pairing Code button missing under Tailscale walkthrough")
        attachScreenshot("4-setup-step2-anywhere-linux-bottom")

        scrollUpUntilVisible(tailscaleSystems, in: app)
        tailscaleSystems.buttons["Windows"].tap()
        XCTAssertTrue(tailscaleSystems.buttons["Windows"].isSelected, "Step 2 did not switch to Windows")
        XCTAssertTrue(tailscaleStep3.label.contains("PowerShell"), "Steps did not follow the choice, got: \(tailscaleStep3.label)")
        attachScreenshot("4b-setup-step2-anywhere-windows-choice")

        let backButton = app.buttons["setupFlowBackButton"]
        scrollUntilVisible(backButton, in: app)
        backButton.tap()
        XCTAssertTrue(systems.waitForExistence(timeout: 5), "Did not return to Step 1")
        XCTAssertTrue(systems.buttons["Windows"].isSelected, "Step 1 should follow the computer chosen on step 2")
        XCTAssertTrue(command.label.contains("install.ps1"), "Expected the Windows command, got: \(command.label)")
        app.buttons["setupFlowNextButton"].tap()
        scrollUntilVisible(tailscaleStep3, in: app)
        let tailscaleCommand = app.staticTexts["tailscaleCommandText"]
        scrollUntilVisible(tailscaleCommand, in: app)
        XCTAssertEqual(tailscaleCommand.label, "tailscale serve --bg http://127.0.0.1:8765")
        let copyTailscaleCommand = app.buttons["copyTailscaleCommandButton"]
        scrollUntilVisible(copyTailscaleCommand, in: app)
        copyTailscaleCommand.tap()
        XCTAssertTrue(copyTailscaleCommand.label.contains("Copied"), "Tailscale Copy did not confirm")
        let shareTailscaleCommand = app.buttons["shareTailscaleCommandButton"]
        scrollUntilVisible(shareTailscaleCommand, in: app)
        XCTAssertTrue(shareTailscaleCommand.isHittable, "Tailscale Share button is missing")
        XCTAssertTrue(
            tailscaleStep3.label.contains("as administrator"),
            "Windows Tailscale step should ask for PowerShell as administrator, got: \(tailscaleStep3.label)"
        )
        attachScreenshot("5-setup-step2-anywhere-windows-copy-share")
        shareTailscaleCommand.tap()
        checkTailscaleShare(in: app)

        app.buttons["setupFlowSkipButton"].tap()
        XCTAssertTrue(
            app.buttons["scanPairingCodeButton"].waitForExistence(timeout: 5),
            "Skip did not reach Settings"
        )
        scrollUntilVisible(pairingCodeHint, in: app)
        XCTAssertTrue(pairingCodeHint.isHittable, "Settings does not name the voice-qr command")
    }

    @MainActor
    func testSetupGuideShowsBothConnectionChoicesAndTailscaleWalkthrough() throws {
        let app = XCUIApplication()
        launchUnpaired(app)

        XCTAssertTrue(app.buttons["setupFlowSkipButton"].waitForExistence(timeout: 15))
        app.buttons["setupFlowSkipButton"].tap()

        let link = app.descendants(matching: .any)["setupGuideLink"]
        scrollUntilVisible(link, in: app)
        XCTAssertTrue(link.waitForExistence(timeout: 5), "Setup Guide link not found")
        link.tap()

        let anywhereText = app.staticTexts["dictateAnywhereText"]
        XCTAssertTrue(anywhereText.waitForExistence(timeout: 5), "Setup Guide should say where the words land")
        XCTAssertTrue(anywhereText.label.contains("where your cursor is"))
        XCTAssertTrue(app.staticTexts["installCommandText"].waitForExistence(timeout: 5))
        let macPermissionNote = app.staticTexts["macPermissionNote"]
        scrollUntilVisible(macPermissionNote, in: app)
        XCTAssertTrue(macPermissionNote.label.contains("python3 or python3.12"), "Setup Guide should name the macOS permission entry")
        let sameWiFiButton = app.buttons["connectionModeSameWiFiButton"]
        scrollUntilVisible(sameWiFiButton, in: app)
        XCTAssertTrue(sameWiFiButton.isSelected, "Setup Guide should preselect Same Wi-Fi")
        let sameWiFiStep1 = app.staticTexts["sameWiFiStep1"]
        scrollUntilVisible(sameWiFiStep1, in: app)
        XCTAssertTrue(sameWiFiStep1.exists, "Setup Guide should show Same Wi-Fi steps by default")
        XCTAssertFalse(app.staticTexts["tailscaleStep1"].exists, "Tailscale steps should be hidden until Anywhere is chosen")
        let tailscaleSystems = app.segmentedControls["tailscaleComputerSystemPicker"]
        XCTAssertFalse(tailscaleSystems.exists, "Same Wi-Fi should not show a computer choice")
        attachScreenshot("6-setup-guide-same-wifi")

        let anywhereButton = app.buttons["connectionModeAnywhereButton"]
        scrollUpUntilVisible(anywhereButton, in: app)
        anywhereButton.tap()
        scrollUntilVisible(tailscaleSystems, in: app)
        XCTAssertTrue(tailscaleSystems.buttons["macOS"].isSelected, "Tailscale steps should start with the install command's computer")
        attachScreenshot("7-setup-guide-anywhere")
        tailscaleSystems.buttons["Windows"].tap()
        XCTAssertTrue(tailscaleSystems.buttons["Windows"].isSelected, "Tailscale steps did not switch to Windows")
        let tailscaleStep1 = app.staticTexts["tailscaleStep1"]
        scrollUntilVisible(tailscaleStep1, in: app)
        XCTAssertTrue(tailscaleStep1.waitForExistence(timeout: 5), "Setup Guide did not show Tailscale walkthrough")
        attachScreenshot("7b-setup-guide-anywhere-windows-choice")

        let systems = app.segmentedControls["computerSystemPicker"]
        scrollUpUntilVisible(systems, in: app)
        XCTAssertTrue(systems.buttons["Windows"].isSelected, "Install command should follow the choice above the Tailscale steps")
        XCTAssertTrue(app.staticTexts["installCommandText"].label.contains("install.ps1"), "Expected the Windows install command")
        let tailscaleCommand = app.staticTexts["tailscaleCommandText"]
        scrollUntilVisible(tailscaleCommand, in: app)
        XCTAssertEqual(tailscaleCommand.label, "tailscale serve --bg http://127.0.0.1:8765")
        let copyTailscaleCommand = app.buttons["copyTailscaleCommandButton"]
        scrollUntilVisible(copyTailscaleCommand, in: app)
        copyTailscaleCommand.tap()
        XCTAssertTrue(copyTailscaleCommand.label.contains("Copied"), "Setup Guide Tailscale Copy did not confirm")
        let shareTailscaleCommand = app.buttons["shareTailscaleCommandButton"]
        scrollUntilVisible(shareTailscaleCommand, in: app)
        XCTAssertTrue(shareTailscaleCommand.isHittable, "Setup Guide Tailscale Share button is missing")
        attachScreenshot("8-setup-guide-anywhere-windows-copy-share")
        shareTailscaleCommand.tap()
        checkTailscaleShare(in: app)

        scrollUpUntilVisible(systems, in: app)
        systems.buttons["macOS"].tap()
        scrollUntilVisible(tailscaleSystems, in: app)
        XCTAssertTrue(tailscaleSystems.buttons["macOS"].isSelected, "Tailscale steps should follow the install command's choice")
        scrollUntilVisible(app.staticTexts["tailscaleStep3"], in: app)
        XCTAssertFalse(app.staticTexts["tailscaleCommandText"].exists, "macOS should use the installer rerun step")
        scrollUpUntilVisible(systems, in: app)
        systems.buttons["Windows"].tap()
        scrollUntilVisible(sameWiFiButton, in: app)
        sameWiFiButton.tap()
        XCTAssertFalse(app.staticTexts["tailscaleCommandText"].exists, "Same Wi-Fi should hide the Tailscale command")
        XCTAssertTrue(tailscaleSystems.waitForNonExistence(timeout: 5), "Same Wi-Fi should hide the computer choice")
    }

    @MainActor
    func testSetupGuideListsTheTriggersEasiestFirst() throws {
        let app = XCUIApplication()
        launchUnpaired(app)

        XCTAssertTrue(app.buttons["setupFlowSkipButton"].waitForExistence(timeout: 15))
        app.buttons["setupFlowSkipButton"].tap()
        let link = app.descendants(matching: .any)["setupGuideLink"]
        scrollUntilVisible(link, in: app)
        link.tap()
        XCTAssertTrue(app.staticTexts["installCommandText"].waitForExistence(timeout: 5))

        // Scrolling only down finds each one only when it is below the one before.
        let sections = ["guideLockScreenControl", "guideActionButton", "guideLockScreenWidget", "guideControlCenter", "guideStopText"]
        var previous: XCUIElement?
        for identifier in sections {
            let section = app.staticTexts[identifier]
            scrollUntilVisible(section, in: app)
            XCTAssertTrue(section.exists, "\(identifier) not found")
            if let previous, previous.exists {
                XCTAssertLessThan(previous.frame.minY, section.frame.minY, identifier)
            }
            previous = section
            if identifier == "guideLockScreenWidget" {
                let footer = app.staticTexts["guideWidgetFooter"]
                scrollUntilVisible(footer, in: app)
                XCTAssertTrue(footer.label.contains("If iOS opens the app instead, it records there at once"), "The widget footer should say that iOS can open the app")
            }
        }
        XCTAssertTrue(app.staticTexts["guideStopText"].label.contains("Face ID or your passcode"))
        attachScreenshot("9-setup-guide-triggers")
    }

    @MainActor
    func testTailscaleComputerChoiceWorksWithTheLargestText() throws {
        let app = XCUIApplication()
        app.launchArguments += ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"]
        launchUnpaired(app)

        // The list only creates rows near the screen, and at this size the rows below start further down.
        XCTAssertTrue(app.buttons["setupFlowSkipButton"].waitForExistence(timeout: 15))
        let nextButton = app.buttons["setupFlowNextButton"]
        scrollUntilVisible(nextButton, in: app)
        nextButton.tap()

        let anywhereButton = app.buttons["connectionModeAnywhereButton"]
        XCTAssertTrue(app.navigationBars["Step 2 of 2"].waitForExistence(timeout: 5), "Step 2 did not open")
        scrollUntilVisible(anywhereButton, in: app)
        anywhereButton.tap()

        let tailscaleSystems = app.segmentedControls["tailscaleComputerSystemPicker"]
        scrollUntilVisible(tailscaleSystems, in: app)
        tailscaleSystems.buttons["Windows"].tap()
        XCTAssertTrue(tailscaleSystems.buttons["Windows"].isSelected, "Computer choice did not switch to Windows")
        attachScreenshot("10-setup-step2-anywhere-windows-largest-text")

        let tailscaleCommand = app.staticTexts["tailscaleCommandText"]
        scrollUntilVisible(tailscaleCommand, in: app)
        XCTAssertEqual(tailscaleCommand.label, "tailscale serve --bg http://127.0.0.1:8765")
    }
}
