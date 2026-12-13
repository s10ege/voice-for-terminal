import Security
import XCTest
@testable import VoiceBridge

private final class InMemoryTokenStore: TokenStoring, @unchecked Sendable {
    private let lock = NSLock()
    private var storedToken: String?

    func loadToken() -> String? {
        lock.withLock { storedToken }
    }

    func saveToken(_ token: String) throws {
        let trimmed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        lock.withLock {
            storedToken = trimmed.isEmpty ? nil : trimmed
        }
    }

    func deleteToken() throws {
        lock.withLock {
            storedToken = nil
        }
    }
}

final class SettingsStoreTests: XCTestCase {
    private var suiteName: String!
    private var defaults: UserDefaults!
    private var tokenStore: InMemoryTokenStore!

    override func setUp() {
        super.setUp()
        suiteName = "VoiceBridgeTests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)!
        tokenStore = InMemoryTokenStore()
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suiteName)
        defaults = nil
        suiteName = nil
        tokenStore = nil
        super.tearDown()
    }

    func testBaseURLPersistsAndNormalizesTrailingSlashes() {
        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore)
        store.baseURLString = "  https://laptop.tailnet.ts.net///  "

        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://laptop.tailnet.ts.net")

        let reloaded = SettingsStore(userDefaults: defaults, tokenStore: tokenStore)
        XCTAssertEqual(reloaded.resolvedBaseURL?.absoluteString, "https://laptop.tailnet.ts.net")

        reloaded.baseURLString = "   "
        XCTAssertNil(reloaded.resolvedBaseURL)
    }

    func testNormalizeBaseURLValidation() {
        XCTAssertEqual(
            SettingsStore.normalizeBaseURL("https://omarchy.tailnet.ts.net")?.absoluteString,
            "https://omarchy.tailnet.ts.net"
        )
        XCTAssertEqual(
            SettingsStore.normalizeBaseURL("https://omarchy.tailnet.ts.net:8443/")?.absoluteString,
            "https://omarchy.tailnet.ts.net:8443"
        )
        XCTAssertNil(SettingsStore.normalizeBaseURL(""))
        XCTAssertNil(SettingsStore.normalizeBaseURL("omarchy.tailnet.ts.net"))
        XCTAssertNil(SettingsStore.normalizeBaseURL("ftp://omarchy.tailnet.ts.net"))
        XCTAssertNil(SettingsStore.normalizeBaseURL("https://"))
    }

    func testTokenPersistenceAndIsConfigured() throws {
        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore)
        XCTAssertFalse(store.isConfigured)

        store.baseURLString = "https://laptop.tailnet.ts.net"
        XCTAssertFalse(store.isConfigured)

        try store.saveToken("  my-bearer-token  ")
        XCTAssertEqual(store.loadToken(), "my-bearer-token")
        XCTAssertTrue(store.isConfigured)

        try store.clearToken()
        XCTAssertEqual(store.loadToken(), "")
        XCTAssertFalse(store.isConfigured)
    }

    func testPendingRecordingURLPersistence() {
        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore)
        XCTAssertNil(store.pendingRecordingURL)

        let url = URL(fileURLWithPath: "/tmp/voicebridge-sample.m4a")
        store.pendingRecordingURL = url
        XCTAssertEqual(store.pendingRecordingURL?.path, url.path)

        store.pendingRecordingURL = nil
        XCTAssertNil(store.pendingRecordingURL)
    }

    func testKeychainAddQueryUsesAfterFirstUnlockAccessibility() {
        let keychain = KeychainTokenStore(service: "com.example.voicebridge.test", account: "token")
        let query = keychain.makeAddQuery(data: Data("abc".utf8))

        let accessible = query[kSecAttrAccessible as String] as? String
        XCTAssertEqual(accessible, kSecAttrAccessibleAfterFirstUnlock as String)
        XCTAssertEqual(query[kSecAttrService as String] as? String, "com.example.voicebridge.test")
        XCTAssertEqual(query[kSecAttrAccount as String] as? String, "token")
    }
}
