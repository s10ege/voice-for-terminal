import XCTest
@testable import VoiceForTerminal

private final class SetupFlowTokenStore: TokenStoring, @unchecked Sendable {
    private let lock = NSLock()
    private var token: String?

    func loadToken() -> String? { lock.withLock { token } }
    func saveToken(_ token: String) throws { lock.withLock { self.token = token } }
}

final class SetupFlowTests: XCTestCase {
    private var suiteName: String!
    private var defaults: UserDefaults!

    override func setUp() {
        super.setUp()
        suiteName = "VoiceForTerminalTests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)!
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suiteName)
        defaults = nil
        suiteName = nil
        super.tearDown()
    }

    func testInstallCommandPerComputerSystem() {
        let unix = "curl -fsSL https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.sh | bash"
        XCTAssertEqual(ComputerSystem.macOS.installCommand, unix)
        XCTAssertEqual(ComputerSystem.linux.installCommand, unix)
        XCTAssertEqual(
            ComputerSystem.windows.installCommand,
            "irm https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.ps1 | iex"
        )
        XCTAssertEqual(ComputerSystem.allCases.map(\.displayName), ["macOS", "Windows", "Linux"])
    }

    func testUnixInstallCommandMatchesTheReadme() throws {
        let readmeURL = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("README.md")
        guard let readme = try? String(contentsOf: readmeURL, encoding: .utf8) else {
            throw XCTSkip("README.md is not readable from the test host")
        }
        XCTAssertTrue(readme.contains(ComputerSystem.macOS.installCommand))
    }

    func testGateOpensAtLaunchWhenNoReceiverIsPaired() {
        let store = SettingsStore(userDefaults: defaults, tokenStore: SetupFlowTokenStore())
        var gate = SetupFlowLaunchGate()

        gate.evaluateAtLaunch(isConfigured: store.isConfigured)

        XCTAssertTrue(gate.isPresented)
    }

    func testGateStaysClosedWhenAReceiverIsPaired() throws {
        let store = SettingsStore(userDefaults: defaults, tokenStore: SetupFlowTokenStore())
        store.baseURLString = "https://laptop.tailnet.ts.net"
        try store.saveToken("my-bearer-token")
        var gate = SetupFlowLaunchGate()

        gate.evaluateAtLaunch(isConfigured: store.isConfigured)

        XCTAssertFalse(gate.isPresented)
    }

    func testDismissBySkipOrDoneClosesTheFlowAndItDoesNotReopenInTheSameLaunch() {
        var gate = SetupFlowLaunchGate()
        gate.evaluateAtLaunch(isConfigured: false)

        gate.dismiss()
        XCTAssertFalse(gate.isPresented)

        gate.evaluateAtLaunch(isConfigured: false)
        XCTAssertFalse(gate.isPresented)
    }

    func testOnlyAConnectedStatusMovesTheFlowOn() {
        XCTAssertFalse(ConnectionStatus.idle.isConnected)
        XCTAssertFalse(ConnectionStatus.testing.isConnected)
        XCTAssertFalse(ConnectionStatus.failed("No answer").isConnected)
        XCTAssertTrue(ConnectionStatus.connected(.localNetwork).isConnected)
        XCTAssertTrue(ConnectionStatus.connected(.tailscale).isConnected)
    }

    func testOnlyAFailedConnectionTestOffersTestAgain() {
        XCTAssertTrue(ConnectionStatus.failed("No answer").isFailed)
        for status in [ConnectionStatus.idle, .testing, .connected(.localNetwork)] {
            XCTAssertFalse(status.isFailed)
        }
    }

    func testConnectionModeDefaultsToSameWiFiWithPlainTitles() {
        XCTAssertEqual(SetupConnectionMode.defaultMode, .sameWiFi)
        XCTAssertEqual(
            SetupConnectionMode.allCases.map(\.title),
            ["Same Wi-Fi", "Anywhere (needs Tailscale)"]
        )
        XCTAssertTrue(SetupConnectionMode.sameWiFi.subtitle.contains("Nothing extra to install"))
        XCTAssertTrue(SetupConnectionMode.anywhere.subtitle.contains("cellular"))
    }

    func testSameWiFiStepsStayStreamlinedWithoutTailscale() {
        for system in ComputerSystem.allCases {
            let steps = SetupConnectionMode.sameWiFi.steps(for: system)
            XCTAssertEqual(steps.map(\.number), [1, 2, 3])
            XCTAssertEqual(steps[0].text, "Keep your iPhone on the same Wi-Fi as your computer.")
            let combined = steps.map(\.text).joined(separator: " ")
            XCTAssertTrue(combined.contains("same Wi-Fi"))
            XCTAssertTrue(combined.contains("Pairing QR code"))
            XCTAssertTrue(combined.contains("Save & Test"))
            XCTAssertTrue(combined.contains("local network"))
            XCTAssertFalse(combined.localizedCaseInsensitiveContains("nothing extra"))
            XCTAssertFalse(combined.localizedCaseInsensitiveContains("tailscale"))
        }
        XCTAssertTrue(SetupConnectionMode.sameWiFi.stepsFooter.hasPrefix("Your Receiver is found by name"))
        XCTAssertFalse(SetupConnectionMode.sameWiFi.stepsFooter.localizedCaseInsensitiveContains("nothing extra"))
    }

    func testAnywhereStepsCoverTailscaleWalkthroughPerComputerSystem() {
        for system in ComputerSystem.allCases {
            let steps = SetupConnectionMode.anywhere.steps(for: system)
            XCTAssertEqual(steps.map(\.number), [1, 2, 3, 4])
            XCTAssertTrue(steps[0].text.contains("iPhone"))
            XCTAssertTrue(steps[0].text.contains("computer"))
            XCTAssertTrue(steps[0].text.contains("same Tailscale account"))

            XCTAssertTrue(steps[1].text.contains("MagicDNS"))
            XCTAssertTrue(steps[1].text.contains("HTTPS Certificates"))
            XCTAssertTrue(steps[1].text.contains("Enable HTTPS"))
            XCTAssertTrue(steps[1].text.contains("Serve"))
            XCTAssertTrue(steps[1].text.contains("https://"))

            XCTAssertTrue((steps[2].command ?? steps[2].text).contains("tailscale serve --bg"))
            XCTAssertTrue(steps[2].text.contains("Pairing QR code"))

            XCTAssertTrue(steps[3].text.contains("Scan Pairing Code"))
            XCTAssertTrue(steps[3].text.contains("Save & Test"))
            XCTAssertTrue(steps[3].text.contains("Settings"))
            XCTAssertTrue(steps[3].text.contains("Test Connection"))
        }

        let windowsExposeStep = SetupConnectionMode.anywhere.steps(for: .windows)[2].text
        XCTAssertTrue(windowsExposeStep.contains("in PowerShell as administrator"))
        XCTAssertTrue(windowsExposeStep.contains("type voice-qr in a new, normal PowerShell window"))
        XCTAssertFalse(windowsExposeStep.contains("install command"))

        let macExposeStep = SetupConnectionMode.anywhere.steps(for: .macOS)[2].text
        let linuxExposeStep = SetupConnectionMode.anywhere.steps(for: .linux)[2].text
        XCTAssertTrue(macExposeStep.contains("install command"))
        XCTAssertTrue(linuxExposeStep.contains("install command"))
        XCTAssertFalse(macExposeStep.contains("PowerShell"))
        XCTAssertFalse(linuxExposeStep.contains("PowerShell"))
        XCTAssertTrue(SetupConnectionMode.anywhere.stepsFooter.contains("Same Wi-Fi first"))
        XCTAssertTrue(SetupConnectionMode.anywhere.stepsFooter.contains("Tailscale"))
    }

    func testOnlyWindowsAnywhereStepsIncludeTheExactTailscaleCommand() {
        for system in ComputerSystem.allCases {
            XCTAssertTrue(SetupConnectionMode.sameWiFi.steps(for: system).compactMap(\.command).isEmpty)
            let commands = SetupConnectionMode.anywhere.steps(for: system).compactMap(\.command)
            XCTAssertEqual(commands, system == .windows ? ["tailscale serve --bg http://127.0.0.1:8765"] : [])
        }
    }

    func testSetupFlowStateTracksStepsAndConnectionMode() {
        var state = SetupFlowState()
        XCTAssertEqual(state.step, .install)
        XCTAssertEqual(state.navigationTitle, "Step 1 of 2")
        XCTAssertEqual(state.computerSystem, .macOS)
        XCTAssertEqual(state.connectionMode, .sameWiFi)

        state.computerSystem = .windows
        state.advanceToPair()
        XCTAssertEqual(state.step, .pair)
        XCTAssertEqual(state.navigationTitle, "Step 2 of 2")

        state.connectionMode = .anywhere

        state.returnToInstall()
        XCTAssertEqual(state.step, .install)
        XCTAssertEqual(state.connectionMode, .anywhere)
        XCTAssertEqual(state.computerSystem, .windows)
    }

    func testComputerSystemIsSharedByInstallCommandAndTailscaleSteps() {
        var state = SetupFlowState()
        state.computerSystem = .linux
        state.connectionMode = .anywhere
        state.advanceToPair()
        XCTAssertEqual(state.computerSystem, .linux)

        state.computerSystem = .windows
        XCTAssertEqual(
            state.connectionMode.steps(for: state.computerSystem).compactMap(\.command),
            ["tailscale serve --bg http://127.0.0.1:8765"]
        )

        state.returnToInstall()
        XCTAssertTrue(state.computerSystem.installCommand.contains("install.ps1"))
    }
}
