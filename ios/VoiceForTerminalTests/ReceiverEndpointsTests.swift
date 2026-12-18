import XCTest
@testable import VoiceForTerminal

private final class EndpointsTokenStore: TokenStoring, @unchecked Sendable {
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

final class ReceiverEndpointsTests: XCTestCase {
    private static let fingerprint = String(repeating: "0f", count: 32)

    private var suiteName: String!
    private var defaults: UserDefaults!

    override func setUp() {
        super.setUp()
        suiteName = "VoiceForTerminalEndpointsTests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)!
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suiteName)
        defaults = nil
        suiteName = nil
        super.tearDown()
    }

    func testLocalReceiverBuildsAnHTTPSURLFromANormalizedLocalName() throws {
        let receiver = try XCTUnwrap(LocalReceiver(
            host: " VFT-1a2b3c4d.local ",
            port: 8766,
            fingerprint: " \(Self.fingerprint.uppercased()) "
        ))
        XCTAssertEqual(receiver.host, "vft-1a2b3c4d.local")
        XCTAssertEqual(receiver.fingerprint, Self.fingerprint)
        XCTAssertEqual(receiver.baseURL.absoluteString, "https://vft-1a2b3c4d.local:8766")
        XCTAssertEqual(receiver.baseURL.scheme, "https")
    }

    func testLocalReceiverRejectsAnythingButALocalNameAValidPortAndAFullFingerprint() {
        XCTAssertNil(LocalReceiver(host: "laptop.example.com", port: 8766, fingerprint: Self.fingerprint))
        XCTAssertNil(LocalReceiver(host: "192.168.1.20", port: 8766, fingerprint: Self.fingerprint))
        XCTAssertNil(LocalReceiver(host: "localhost", port: 8766, fingerprint: Self.fingerprint))
        XCTAssertNil(LocalReceiver(host: "a/b.local", port: 8766, fingerprint: Self.fingerprint))
        XCTAssertNil(LocalReceiver(host: "a b.local", port: 8766, fingerprint: Self.fingerprint))
        XCTAssertNil(LocalReceiver(host: "vft-1a2b3c4d.local", port: 0, fingerprint: Self.fingerprint))
        XCTAssertNil(LocalReceiver(host: "vft-1a2b3c4d.local", port: 65536, fingerprint: Self.fingerprint))
        XCTAssertNil(LocalReceiver(host: "vft-1a2b3c4d.local", port: 8766, fingerprint: "abcd"))
        XCTAssertNil(LocalReceiver(host: "vft-1a2b3c4d.local", port: 8766, fingerprint: String(repeating: "z", count: 64)))
    }

    func testLocalReceiverPersistsAcrossReloadsAndCanBeCleared() throws {
        let store = SettingsStore(userDefaults: defaults, tokenStore: EndpointsTokenStore())
        XCTAssertNil(store.localReceiver)

        store.localReceiver = LocalReceiver(host: "vft-1a2b3c4d.local", port: 8766, fingerprint: Self.fingerprint)

        let reloaded = SettingsStore(userDefaults: defaults, tokenStore: EndpointsTokenStore())
        XCTAssertEqual(reloaded.localReceiver?.baseURL.absoluteString, "https://vft-1a2b3c4d.local:8766")
        XCTAssertEqual(reloaded.localReceiver?.fingerprint, Self.fingerprint)

        reloaded.localReceiver = nil
        XCTAssertNil(SettingsStore(userDefaults: defaults, tokenStore: EndpointsTokenStore()).localReceiver)
    }

    func testStoredLocalReceiverWithATamperedFingerprintIsIgnored() {
        let store = SettingsStore(userDefaults: defaults, tokenStore: EndpointsTokenStore())
        store.localReceiver = LocalReceiver(host: "vft-1a2b3c4d.local", port: 8766, fingerprint: Self.fingerprint)
        defaults.set("not-a-fingerprint", forKey: "voice-for-terminal.localFingerprint")

        XCTAssertNil(store.localReceiver)
    }

    func testEndpointsListWiFiBeforeTailscale() {
        let store = SettingsStore(userDefaults: defaults, tokenStore: EndpointsTokenStore())
        XCTAssertTrue(store.receiverEndpoints.isEmpty)

        store.baseURLString = "https://laptop.example.ts.net"
        XCTAssertNil(store.receiverEndpoints.local)
        XCTAssertEqual(store.receiverEndpoints.tailscaleURL?.absoluteString, "https://laptop.example.ts.net")

        store.localReceiver = LocalReceiver(host: "vft-1a2b3c4d.local", port: 8766, fingerprint: Self.fingerprint)
        XCTAssertEqual(store.receiverEndpoints.local?.host, "vft-1a2b3c4d.local")
        XCTAssertEqual(store.receiverEndpoints.tailscaleURL?.absoluteString, "https://laptop.example.ts.net")
    }

    func testIsConfiguredAcceptsAWiFiOnlyPairing() throws {
        let store = SettingsStore(userDefaults: defaults, tokenStore: EndpointsTokenStore())
        store.localReceiver = LocalReceiver(host: "vft-1a2b3c4d.local", port: 8766, fingerprint: Self.fingerprint)
        XCTAssertFalse(store.isConfigured, "A token is still required")

        try store.saveToken("my-bearer-token")
        XCTAssertTrue(store.isConfigured)
        XCTAssertNil(store.resolvedBaseURL)
    }
}
