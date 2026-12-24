import XCTest
@testable import VoiceForTerminal

private final class InMemoryPairingTokenStore: TokenStoring, @unchecked Sendable {
    private let lock = NSLock()
    private var storedToken: String?

    func loadToken() -> String? {
        lock.withLock { storedToken }
    }

    func saveToken(_ token: String) throws {
        lock.withLock {
            storedToken = token
        }
    }
}

final class PairingRequestTests: XCTestCase {
    private var suiteName: String!
    private var defaults: UserDefaults!

    override func setUp() {
        super.setUp()
        suiteName = "VoiceForTerminalPairingTests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)!
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suiteName)
        defaults = nil
        suiteName = nil
        super.tearDown()
    }

    func testParseAcceptsVersionOnePayload() {
        assertParses(
            #"{"v":1,"url":"https://laptop.example.ts.net","token":"abc123"}"#,
            baseURL: "https://laptop.example.ts.net",
            token: "abc123"
        )
        assertParses(
            #"{"token":"tok+123=&x?#","url":"https://laptop.example.ts.net:8443/","v":1}"#,
            baseURL: "https://laptop.example.ts.net:8443",
            token: "tok+123=&x?#"
        )
        assertParses(
            #"{"v":1,"url":"http://localhost:8765","token":"local-token"}"#,
            baseURL: "http://localhost:8765",
            token: "local-token"
        )
        assertParses(
            #"{"v":1,"url":" https://laptop.example.ts.net ","token":"  abc123\n"}"#,
            baseURL: "https://laptop.example.ts.net",
            token: "abc123"
        )
    }

    func testParseIgnoresUnknownExtraKeys() {
        assertParses(
            #"{"v":1,"url":"https://laptop.example.ts.net","token":"abc123","name":"omarchy","extra":{"n":2}}"#,
            baseURL: "https://laptop.example.ts.net",
            token: "abc123"
        )
    }

    func testParseRejectsWrongVersion() {
        let codes = [
            #"{"url":"https://laptop.example.ts.net","token":"abc123"}"#,
            #"{"v":0,"url":"https://laptop.example.ts.net","token":"abc123"}"#,
            #"{"v":3,"url":"https://laptop.example.ts.net","token":"abc123"}"#,
            #"{"v":"1","url":"https://laptop.example.ts.net","token":"abc123"}"#,
        ]
        for code in codes {
            XCTAssertNil(PairingRequest.parse(code), "Expected rejection for \(code)")
        }
    }

    func testParseRejectsMissingOrEmptyFields() {
        let codes = [
            #"{"v":1,"token":"abc123"}"#,
            #"{"v":1,"url":"","token":"abc123"}"#,
            #"{"v":1,"url":"   ","token":"abc123"}"#,
            #"{"v":1,"url":"https://laptop.example.ts.net"}"#,
            #"{"v":1,"url":"https://laptop.example.ts.net","token":""}"#,
            #"{"v":1,"url":"https://laptop.example.ts.net","token":"  \n"}"#,
            #"{"v":1,"url":"https://laptop.example.ts.net","token":null}"#,
        ]
        for code in codes {
            XCTAssertNil(PairingRequest.parse(code), "Expected rejection for \(code)")
        }
    }

    func testParseRejectsPlainHTTPToNonLocalhostAndDisguisedHosts() {
        let urls = [
            "http://laptop.example.ts.net",
            "http://100.101.102.103:8765",
            "http://127.0.0.1:8765",
            "ftp://laptop.example.ts.net",
            "https://laptop.example.ts.net@attacker.example",
            "https://laptop.example.ts.net?next=attacker.example",
            "https://laptop.example.ts.net#attacker.example",
        ]
        for url in urls {
            let code = #"{"v":1,"url":"\#(url)","token":"secret-token"}"#
            XCTAssertNil(PairingRequest.parse(code), "Expected rejection for \(url)")
        }
    }

    func testParseRejectsNonJSONText() {
        let codes = [
            "",
            "hello",
            "https://laptop.example.ts.net",
            "voice-for-terminal://pair?url=https%3A%2F%2Flaptop.example.ts.net&token=abc123",
            #"[{"v":1,"url":"https://laptop.example.ts.net","token":"abc123"}]"#,
            #"{"v":1,"url":"https://laptop.example.ts.net","token":"abc123""#,
        ]
        for code in codes {
            XCTAssertNil(PairingRequest.parse(code), "Expected rejection for \(code)")
        }
    }

    func testDisplayShowsHostAndPortAndRedactsToken() throws {
        let request = try XCTUnwrap(PairingRequest.parse(
            #"{"v":1,"url":"https://laptop.example.ts.net:8443/receiver","token":"super-secret-token"}"#
        ))
        XCTAssertEqual(request.displayServerAddress, "laptop.example.ts.net:8443")
        XCTAssertNil(request.local)
        let plain = try XCTUnwrap(PairingRequest.parse(
            #"{"v":1,"url":"https://laptop.example.ts.net","token":"t"}"#
        ))
        XCTAssertEqual(plain.displayServerAddress, "laptop.example.ts.net")
        XCTAssertFalse(request.description.contains("super-secret-token"))
        XCTAssertFalse(request.debugDescription.contains("super-secret-token"))
        XCTAssertFalse("\(request)".contains("super-secret-token"))
    }

    @MainActor
    func testStagedPairingCodeSavesNothingUntilConfirmed() throws {
        let store = SettingsStore(
            userDefaults: defaults,
            tokenStore: InMemoryPairingTokenStore(),
            recordingsDirectory: FileManager.default.temporaryDirectory
        )
        store.baseURLString = "https://old-laptop.tailnet.ts.net"
        try store.saveToken("old-token")
        let coordinator = DictationCoordinator(settingsStore: store, observeAudioInterruptions: false)
        let code = #"{"v":1,"url":"https://new-laptop.tailnet.ts.net","token":"new-token"}"#

        XCTAssertFalse(coordinator.stagePairingCode("not a pairing code"))
        XCTAssertNil(coordinator.pendingPairingRequest)
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://old-laptop.tailnet.ts.net")
        XCTAssertEqual(store.loadToken(), "old-token")

        XCTAssertTrue(coordinator.stagePairingCode(code))
        XCTAssertEqual(coordinator.pendingPairingRequest?.tailscaleURL?.absoluteString, "https://new-laptop.tailnet.ts.net")
        XCTAssertEqual(coordinator.pendingPairingRequest?.token, "new-token")
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://old-laptop.tailnet.ts.net")
        XCTAssertEqual(store.loadToken(), "old-token")

        coordinator.cancelPendingPairing()
        XCTAssertNil(coordinator.pendingPairingRequest)
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://old-laptop.tailnet.ts.net")
        XCTAssertEqual(store.loadToken(), "old-token")

        XCTAssertTrue(coordinator.stagePairingCode(code))
        let confirmed = try XCTUnwrap(coordinator.pendingPairingRequest)
        coordinator.cancelPendingPairing()
        try coordinator.applyPairing(confirmed)

        XCTAssertNil(coordinator.pendingPairingRequest)
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://new-laptop.tailnet.ts.net")
        XCTAssertEqual(store.loadToken(), "new-token")
        XCTAssertTrue(store.isConfigured)
    }

    // MARK: Version 2 (same Wi-Fi) and the examples shared with the laptop tests

    private static let fingerprint = String(repeating: "ab", count: 32)

    func testParseAcceptsVersionTwoPayloadWithAndWithoutTailscale() throws {
        let wifiOnly = try XCTUnwrap(PairingRequest.parse(
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"\#(Self.fingerprint)","token":"abc123"}"#
        ))
        XCTAssertEqual(wifiOnly.local?.host, "vft-1a2b3c4d.local")
        XCTAssertEqual(wifiOnly.local?.port, 8766)
        XCTAssertEqual(wifiOnly.local?.fingerprint, Self.fingerprint)
        XCTAssertEqual(wifiOnly.local?.baseURL.absoluteString, "https://vft-1a2b3c4d.local:8766")
        XCTAssertNil(wifiOnly.tailscaleURL)
        XCTAssertEqual(wifiOnly.token, "abc123")
        XCTAssertEqual(wifiOnly.displayServerAddress, "vft-1a2b3c4d.local:8766")

        let both = try XCTUnwrap(PairingRequest.parse(
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"\#(Self.fingerprint)","token":"abc123","ts":"https://laptop.example.ts.net"}"#
        ))
        XCTAssertEqual(both.local?.displayAddress, "vft-1a2b3c4d.local:8766")
        XCTAssertEqual(both.tailscaleURL?.absoluteString, "https://laptop.example.ts.net")
        XCTAssertEqual(both.displayServerAddress, "vft-1a2b3c4d.local:8766 and laptop.example.ts.net")
    }

    func testParseNormalizesFingerprintAndHostCase() throws {
        let request = try XCTUnwrap(PairingRequest.parse(
            #"{"v":2,"host":"VFT-1A2B3C4D.LOCAL","port":8766,"fp":"\#(Self.fingerprint.uppercased())","token":"t"}"#
        ))
        XCTAssertEqual(request.local?.host, "vft-1a2b3c4d.local")
        XCTAssertEqual(request.local?.fingerprint, Self.fingerprint)
    }

    func testParseRejectsMalformedVersionTwoPayloads() {
        let fp = Self.fingerprint
        let codes = [
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"token":"t"}"#,
            #"{"v":2,"port":8766,"fp":"\#(fp)","token":"t"}"#,
            #"{"v":2,"host":"vft-1a2b3c4d.local","fp":"\#(fp)","token":"t"}"#,
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":0,"fp":"\#(fp)","token":"t"}"#,
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":65536,"fp":"\#(fp)","token":"t"}"#,
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":"8766","fp":"\#(fp)","token":"t"}"#,
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"abcd","token":"t"}"#,
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"\#(String(repeating: "g", count: 64))","token":"t"}"#,
            #"{"v":2,"host":"laptop.example.com","port":8766,"fp":"\#(fp)","token":"t"}"#,
            #"{"v":2,"host":"192.168.1.20","port":8766,"fp":"\#(fp)","token":"t"}"#,
            #"{"v":2,"host":"evil.local/path","port":8766,"fp":"\#(fp)","token":"t"}"#,
            #"{"v":2,"host":"user@evil.local","port":8766,"fp":"\#(fp)","token":"t"}"#,
            #"{"v":2,"host":".local","port":8766,"fp":"\#(fp)","token":"t"}"#,
            #"{"v":2,"host":"-bad-.local","port":8766,"fp":"\#(fp)","token":"t"}"#,
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"\#(fp)","token":"  "}"#,
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"\#(fp)","token":"t","ts":"http://laptop.example.ts.net"}"#,
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"\#(fp)","token":"t","ts":"http://localhost:8765"}"#,
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"\#(fp)","token":"t","ts":"not a url"}"#,
        ]
        for code in codes {
            XCTAssertNil(PairingRequest.parse(code), "Expected rejection for \(code)")
        }
    }

    func testSharedExamplesParseToTheExpectedFields() throws {
        let examples = try PairingExamples.load()
        XCTAssertFalse(examples.valid.isEmpty)
        for example in examples.valid {
            let request = try XCTUnwrap(PairingRequest.parse(example.code), example.name)
            XCTAssertEqual(request.token, example.expected.token, example.name)
            XCTAssertEqual(request.local?.host, example.expected.localHost, example.name)
            XCTAssertEqual(request.local?.port, example.expected.localPort, example.name)
            XCTAssertEqual(request.local?.fingerprint, example.expected.fingerprint, example.name)
            XCTAssertEqual(request.tailscaleURL?.absoluteString, example.expected.tailscaleURL, example.name)
        }
        XCTAssertEqual(
            Set(examples.valid.map { $0.expected.version }),
            [1, 2],
            "The shared examples must cover both versions"
        )
    }

    func testSharedInvalidExamplesAreRejected() throws {
        let examples = try PairingExamples.load()
        XCTAssertFalse(examples.invalid.isEmpty)
        for example in examples.invalid {
            XCTAssertNil(PairingRequest.parse(example.code), example.name)
        }
    }

    // MARK: Applying a pairing

    @MainActor
    func testApplyingVersionTwoSavesTheLocalReceiverAndTailscaleURL() throws {
        let store = makeStore()
        let coordinator = DictationCoordinator(settingsStore: store, observeAudioInterruptions: false)
        let request = try XCTUnwrap(PairingRequest.parse(
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"\#(Self.fingerprint)","token":"new-token","ts":"https://laptop.example.ts.net"}"#
        ))

        try coordinator.applyPairing(request)

        XCTAssertEqual(store.localReceiver?.baseURL.absoluteString, "https://vft-1a2b3c4d.local:8766")
        XCTAssertEqual(store.localReceiver?.fingerprint, Self.fingerprint)
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://laptop.example.ts.net")
        XCTAssertEqual(store.loadToken(), "new-token")
        XCTAssertTrue(store.isConfigured)
    }

    @MainActor
    func testApplyingWiFiOnlyPairingClearsAnOldTailscaleURL() throws {
        let store = makeStore()
        store.baseURLString = "https://old-laptop.tailnet.ts.net"
        let coordinator = DictationCoordinator(settingsStore: store, observeAudioInterruptions: false)
        let request = try XCTUnwrap(PairingRequest.parse(
            #"{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"\#(Self.fingerprint)","token":"new-token"}"#
        ))

        try coordinator.applyPairing(request)

        XCTAssertNil(store.resolvedBaseURL)
        XCTAssertNotNil(store.localReceiver)
        XCTAssertTrue(store.isConfigured)
    }

    @MainActor
    func testPairingAgainWithTheSameCodeWaitsForANewAnswer() throws {
        let store = makeStore()
        let coordinator = DictationCoordinator(settingsStore: store, observeAudioInterruptions: false)
        let request = try XCTUnwrap(PairingRequest.parse(
            #"{"v":1,"url":"https://laptop.example.ts.net","token":"new-token"}"#
        ))
        try coordinator.applyPairing(request)
        store.pairedToken.rememberAnswer()
        XCTAssertTrue(store.pairedToken.wasAnswered)

        try coordinator.applyPairing(request)

        XCTAssertFalse(store.pairedToken.wasAnswered)
    }

    @MainActor
    func testApplyingVersionOneClearsAPreviousLocalReceiver() throws {
        let store = makeStore()
        store.localReceiver = LocalReceiver(host: "vft-1a2b3c4d.local", port: 8766, fingerprint: Self.fingerprint)
        let coordinator = DictationCoordinator(settingsStore: store, observeAudioInterruptions: false)
        let request = try XCTUnwrap(PairingRequest.parse(
            #"{"v":1,"url":"https://laptop.example.ts.net","token":"new-token"}"#
        ))

        try coordinator.applyPairing(request)

        XCTAssertNil(store.localReceiver)
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://laptop.example.ts.net")
    }

    private func makeStore() -> SettingsStore {
        SettingsStore(
            userDefaults: defaults,
            tokenStore: InMemoryPairingTokenStore(),
            recordingsDirectory: FileManager.default.temporaryDirectory
        )
    }

    private func assertParses(
        _ code: String,
        baseURL: String,
        token: String,
        file: StaticString = #filePath,
        line: UInt = #line
    ) {
        let request = PairingRequest.parse(code)
        XCTAssertEqual(request?.tailscaleURL?.absoluteString, baseURL, file: file, line: line)
        XCTAssertNil(request?.local, file: file, line: line)
        XCTAssertEqual(request?.token, token, file: file, line: line)
    }
}

/// The pairing codes in `docs/pairing-payload-examples.json`, which the laptop tests build and check too.
private struct PairingExamples: Decodable {
    struct Valid: Decodable {
        struct Expected: Decodable {
            let version: Int
            let localHost: String?
            let localPort: Int?
            let fingerprint: String?
            let tailscaleURL: String?
            let token: String
        }

        let name: String
        let code: String
        let expected: Expected
    }

    struct Invalid: Decodable {
        let name: String
        let code: String
    }

    let valid: [Valid]
    let invalid: [Invalid]

    static func load(filePath: String = #filePath) throws -> PairingExamples {
        let repositoryRoot = URL(fileURLWithPath: filePath)
            .deletingLastPathComponent()  // VoiceForTerminalTests
            .deletingLastPathComponent()  // ios
            .deletingLastPathComponent()  // repository root
        let url = repositoryRoot.appendingPathComponent("docs/pairing-payload-examples.json")
        return try JSONDecoder().decode(PairingExamples.self, from: Data(contentsOf: url))
    }
}
