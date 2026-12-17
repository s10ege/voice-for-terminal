import Security
import XCTest
@testable import VoiceForTerminal

private final class InMemoryTokenStore: TokenStoring, @unchecked Sendable {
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

final class SettingsStoreTests: XCTestCase {
    private var suiteName: String!
    private var defaults: UserDefaults!
    private var tokenStore: InMemoryTokenStore!

    override func setUp() {
        super.setUp()
        suiteName = "VoiceForTerminalTests.\(UUID().uuidString)"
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

    func testNormalizeBaseURLRejectsPlainHTTPExceptLocalhost() {
        XCTAssertNil(SettingsStore.normalizeBaseURL("http://omarchy.tailnet.ts.net"))
        XCTAssertNil(SettingsStore.normalizeBaseURL("http://100.101.102.103:8765"))
        XCTAssertNil(SettingsStore.normalizeBaseURL("http://192.168.1.20:8765"))
        XCTAssertNil(SettingsStore.normalizeBaseURL("http://127.0.0.1:8765"))

        XCTAssertEqual(
            SettingsStore.normalizeBaseURL("http://localhost:8765/")?.absoluteString,
            "http://localhost:8765"
        )
    }

    func testNormalizeBaseURLRejectsUserInfoQueryAndFragment() {
        XCTAssertNil(SettingsStore.normalizeBaseURL("https://laptop.tailnet.ts.net@attacker.example"))
        XCTAssertNil(SettingsStore.normalizeBaseURL("https://user:pass@laptop.tailnet.ts.net"))
        XCTAssertNil(SettingsStore.normalizeBaseURL("https://laptop.tailnet.ts.net?next=attacker.example"))
        XCTAssertNil(SettingsStore.normalizeBaseURL("https://laptop.tailnet.ts.net#attacker.example"))

        XCTAssertEqual(
            SettingsStore.normalizeBaseURL("https://laptop.tailnet.ts.net/receiver/")?.absoluteString,
            "https://laptop.tailnet.ts.net/receiver"
        )
    }

    func testIsConfiguredRequiresValidBaseURLAndNonBlankToken() throws {
        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore)
        XCTAssertFalse(store.isConfigured)

        store.baseURLString = "https://laptop.tailnet.ts.net"
        XCTAssertFalse(store.isConfigured)

        try store.saveToken("my-bearer-token")
        XCTAssertTrue(store.isConfigured)

        try store.saveToken("   ")
        XCTAssertFalse(store.isConfigured)

        try store.saveToken("my-bearer-token")
        store.baseURLString = "http://laptop.tailnet.ts.net"
        XCTAssertFalse(store.isConfigured)
    }

    func testPendingRecordingSurvivesDataContainerMove() {
        let oldRecordings = URL(fileURLWithPath: "/containers/OLD-UUID/Library/Application Support/VoiceForTerminal/Recordings", isDirectory: true)
        let newRecordings = URL(fileURLWithPath: "/containers/NEW-UUID/Library/Application Support/VoiceForTerminal/Recordings", isDirectory: true)

        let beforeUpdate = SettingsStore(userDefaults: defaults, tokenStore: tokenStore, recordingsDirectory: oldRecordings)
        XCTAssertNil(beforeUpdate.pendingRecordingURL)
        beforeUpdate.pendingRecordingURL = oldRecordings.appendingPathComponent("dictation-1.m4a")

        let afterUpdate = SettingsStore(userDefaults: defaults, tokenStore: tokenStore, recordingsDirectory: newRecordings)
        XCTAssertEqual(
            afterUpdate.pendingRecordingURL?.path,
            newRecordings.appendingPathComponent("dictation-1.m4a").path
        )

        afterUpdate.pendingRecordingURL = nil
        XCTAssertNil(afterUpdate.pendingRecordingURL)
    }

    func testLanguageDefaultsToAutoAndPersistsAcrossReloads() {
        XCTAssertEqual(DictationLanguage.allCases, [.auto, .turkish, .english])
        XCTAssertEqual(DictationLanguage.auto.displayName, "Auto")
        XCTAssertEqual(DictationLanguage.turkish.displayName, "Turkish")
        XCTAssertEqual(DictationLanguage.english.displayName, "English")
        XCTAssertNil(DictationLanguage.auto.headerValue)
        XCTAssertEqual(DictationLanguage.turkish.headerValue, "tr")
        XCTAssertEqual(DictationLanguage.english.headerValue, "en")

        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore)
        XCTAssertEqual(store.language, .auto)

        store.language = .turkish
        XCTAssertEqual(SettingsStore(userDefaults: defaults, tokenStore: tokenStore).language, .turkish)

        store.language = .english
        XCTAssertEqual(SettingsStore(userDefaults: defaults, tokenStore: tokenStore).language, .english)

        store.language = .auto
        XCTAssertEqual(SettingsStore(userDefaults: defaults, tokenStore: tokenStore).language, .auto)

        defaults.set("zz", forKey: "voice-for-terminal.language")
        XCTAssertEqual(SettingsStore(userDefaults: defaults, tokenStore: tokenStore).language, .auto)
    }

    func testPendingRecordingLanguagePersistsAndClearsWithPendingRecording() {
        let recordings = URL(fileURLWithPath: "/containers/APP/Recordings", isDirectory: true)
        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore, recordingsDirectory: recordings)
        XCTAssertEqual(store.pendingRecordingLanguage, .auto)

        store.pendingRecordingURL = recordings.appendingPathComponent("dictation-1.m4a")
        store.pendingRecordingLanguage = .turkish

        let reloaded = SettingsStore(userDefaults: defaults, tokenStore: tokenStore, recordingsDirectory: recordings)
        XCTAssertEqual(reloaded.pendingRecordingLanguage, .turkish)
        XCTAssertEqual(reloaded.language, .auto)

        reloaded.pendingRecordingURL = nil
        let afterClear = SettingsStore(userDefaults: defaults, tokenStore: tokenStore, recordingsDirectory: recordings)
        XCTAssertNil(afterClear.pendingRecordingURL)
        XCTAssertEqual(afterClear.pendingRecordingLanguage, .auto)
    }

    func testKeychainTokenStoreRoundTripsWithAfterFirstUnlockAccessibility() throws {
        let keychain = KeychainTokenStore(service: "VoiceForTerminalTests.\(UUID().uuidString)", account: "token")
        defer { try? keychain.deleteToken() }

        XCTAssertNil(keychain.loadToken())

        try keychain.saveToken("  first-token \n")
        XCTAssertEqual(keychain.loadToken(), "first-token")

        try keychain.saveToken("second-token")
        XCTAssertEqual(keychain.loadToken(), "second-token")

        let attributesQuery: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychain.service,
            kSecAttrAccount as String: keychain.account,
            kSecReturnAttributes as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var attributes: AnyObject?
        let status = SecItemCopyMatching(attributesQuery as CFDictionary, &attributes)
        XCTAssertEqual(status, errSecSuccess)
        let accessible = (attributes as? [String: Any])?[kSecAttrAccessible as String] as? String
        XCTAssertEqual(accessible, kSecAttrAccessibleAfterFirstUnlock as String)

        try keychain.saveToken("   ")
        XCTAssertNil(keychain.loadToken())
    }
}
