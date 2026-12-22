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

    func testSkipClosesTheFlowAndItDoesNotReopenInTheSameLaunch() {
        var gate = SetupFlowLaunchGate()
        gate.evaluateAtLaunch(isConfigured: false)

        gate.skip()
        XCTAssertFalse(gate.isPresented)

        gate.evaluateAtLaunch(isConfigured: false)
        XCTAssertFalse(gate.isPresented)
    }

    func testFinishClosesTheFlow() {
        var gate = SetupFlowLaunchGate()
        gate.evaluateAtLaunch(isConfigured: false)

        gate.finish()

        XCTAssertFalse(gate.isPresented)
    }

    func testOnlyAConnectedStatusMovesTheFlowOn() {
        XCTAssertFalse(ConnectionStatus.idle.isConnected)
        XCTAssertFalse(ConnectionStatus.testing.isConnected)
        XCTAssertFalse(ConnectionStatus.failed("No answer").isConnected)
        XCTAssertTrue(ConnectionStatus.connected(.localNetwork).isConnected)
        XCTAssertTrue(ConnectionStatus.connected(.tailscale).isConnected)
    }
}
