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
            #"{"v":2,"url":"https://laptop.example.ts.net","token":"abc123"}"#,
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
        XCTAssertEqual(coordinator.pendingPairingRequest?.baseURL.absoluteString, "https://new-laptop.tailnet.ts.net")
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

    private func assertParses(
        _ code: String,
        baseURL: String,
        token: String,
        file: StaticString = #filePath,
        line: UInt = #line
    ) {
        let request = PairingRequest.parse(code)
        XCTAssertEqual(request?.baseURL.absoluteString, baseURL, file: file, line: line)
        XCTAssertEqual(request?.token, token, file: file, line: line)
    }
}
