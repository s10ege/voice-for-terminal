import XCTest
@testable import VoiceBridge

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
        suiteName = "VoiceBridgePairingTests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)!
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suiteName)
        defaults = nil
        suiteName = nil
        super.tearDown()
    }

    func testParseAcceptsVersionOnePayload() {
        XCTAssertEqual(
            PairingRequest.parse(#"{"v":1,"url":"https://laptop.example.ts.net","token":"abc123"}"#),
            PairingRequest(baseURL: URL(string: "https://laptop.example.ts.net")!, token: "abc123")
        )
        XCTAssertEqual(
            PairingRequest.parse(#"{"token":"tok+123=&x?#","url":"https://laptop.example.ts.net:8443/","v":1}"#),
            PairingRequest(baseURL: URL(string: "https://laptop.example.ts.net:8443")!, token: "tok+123=&x?#")
        )
        XCTAssertEqual(
            PairingRequest.parse(#"{"v":1,"url":"http://localhost:8765","token":"local-token"}"#),
            PairingRequest(baseURL: URL(string: "http://localhost:8765")!, token: "local-token")
        )
    }

    func testParseIgnoresUnknownExtraKeys() {
        XCTAssertEqual(
            PairingRequest.parse(#"{"v":1,"url":"https://laptop.example.ts.net","token":"abc123","name":"omarchy","extra":{"n":2}}"#),
            PairingRequest(baseURL: URL(string: "https://laptop.example.ts.net")!, token: "abc123")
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
            "voicebridge://pair?url=https%3A%2F%2Flaptop.example.ts.net&token=abc123",
            #"[{"v":1,"url":"https://laptop.example.ts.net","token":"abc123"}]"#,
            #"{"v":1,"url":"https://laptop.example.ts.net","token":"abc123""#,
        ]
        for code in codes {
            XCTAssertNil(PairingRequest.parse(code), "Expected rejection for \(code)")
        }
    }

    func testDisplayShowsHostAndPortAndRedactsToken() {
        let request = PairingRequest(
            baseURL: URL(string: "https://laptop.example.ts.net:8443/receiver")!,
            token: "super-secret-token"
        )
        XCTAssertEqual(request.displayServerAddress, "laptop.example.ts.net:8443")
        XCTAssertEqual(
            PairingRequest(baseURL: URL(string: "https://laptop.example.ts.net")!, token: "t").displayServerAddress,
            "laptop.example.ts.net"
        )
        XCTAssertFalse(request.description.contains("super-secret-token"))
        XCTAssertFalse(request.debugDescription.contains("super-secret-token"))
        XCTAssertFalse("\(request)".contains("super-secret-token"))
    }

    @MainActor
    func testScannedCodeSavesNothingUntilConfirmed() throws {
        let store = SettingsStore(
            userDefaults: defaults,
            tokenStore: InMemoryPairingTokenStore(),
            recordingsDirectory: FileManager.default.temporaryDirectory
        )
        store.baseURLString = "https://old-laptop.tailnet.ts.net"
        try store.saveToken("old-token")
        let coordinator = DictationCoordinator(settingsStore: store, observeAudioInterruptions: false)

        XCTAssertNil(PairingRequest.parse("not a pairing code"))
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://old-laptop.tailnet.ts.net")
        XCTAssertEqual(store.loadToken(), "old-token")

        let code = #"{"v":1,"url":"https://new-laptop.tailnet.ts.net","token":"new-token"}"#

        // Scan, then dismiss the confirmation with Cancel.
        let cancelled = try XCTUnwrap(PairingRequest.parse(code))
        XCTAssertEqual(cancelled.displayServerAddress, "new-laptop.tailnet.ts.net")
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://old-laptop.tailnet.ts.net")
        XCTAssertEqual(store.loadToken(), "old-token")

        // Scan again, then confirm with Save & Test.
        let confirmed = try XCTUnwrap(PairingRequest.parse(code))
        XCTAssertEqual(store.loadToken(), "old-token")
        let savedURL = try coordinator.applyPairing(confirmed)

        XCTAssertEqual(savedURL.absoluteString, "https://new-laptop.tailnet.ts.net")
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://new-laptop.tailnet.ts.net")
        XCTAssertEqual(store.loadToken(), "new-token")
        XCTAssertTrue(store.isConfigured)
    }
}
