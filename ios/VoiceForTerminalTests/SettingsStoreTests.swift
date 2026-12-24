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

    func testOnlyChangingTheTokenForgetsTheSameWiFiReceiver() throws {
        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore)
        let original = UUID().uuidString
        try store.saveToken(original)
        store.localReceiver = try XCTUnwrap(LocalReceiver(
            host: "example-host.local", port: 443, fingerprint: String(repeating: "a", count: 64)
        ))
        store.baseURLString = "https://example-host"
        XCTAssertNotNil(store.receiverEndpoints.local)
        XCTAssertFalse(try store.saveManualToken(" \(original) "))
        XCTAssertNotNil(store.receiverEndpoints.local)
        XCTAssertTrue(try store.saveManualToken(UUID().uuidString))
        XCTAssertNil(SettingsStore(userDefaults: defaults, tokenStore: tokenStore).receiverEndpoints.local)
        XCTAssertNotNil(store.receiverEndpoints.tailscaleURL)
    }

    func testTypingATokenChangesNothingUntilItIsSaved() throws {
        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore)
        let original = UUID().uuidString
        try store.saveToken(original)
        store.localReceiver = try XCTUnwrap(LocalReceiver(
            host: "example-host.local", port: 443, fingerprint: String(repeating: "a", count: 64)
        ))
        var draft = TokenDraft(savedToken: store.loadToken())
        XCTAssertFalse(draft.isUnsaved)

        draft.text = ""
        XCTAssertTrue(draft.isUnsaved)
        draft.text = "another-token "
        XCTAssertTrue(draft.isUnsaved)
        XCTAssertEqual(store.loadToken(), original)
        XCTAssertNotNil(store.localReceiver)

        draft.undo()
        XCTAssertFalse(draft.isUnsaved)
        XCTAssertEqual(draft.text, original)

        draft.text = " \(original)"
        XCTAssertFalse(draft.isUnsaved)
        XCTAssertFalse(try draft.save(to: store))
        XCTAssertNotNil(store.localReceiver)

        draft.text = "another-token "
        XCTAssertTrue(try draft.save(to: store))
        XCTAssertFalse(draft.isUnsaved)
        XCTAssertEqual(draft.text, "another-token")
        XCTAssertEqual(store.loadToken(), "another-token")
        XCTAssertNil(store.localReceiver)
    }

    func testManualEntryDoesNotReuseARouteLeftWithoutACredential() throws {
        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore)
        store.localReceiver = try XCTUnwrap(LocalReceiver(
            host: "example-host.local", port: 443, fingerprint: String(repeating: "a", count: 64)
        ))
        XCTAssertTrue(try store.saveManualToken(UUID().uuidString))
        XCTAssertNil(store.localReceiver)
    }

    func testFailedTokenChangeKeepsTheSameWiFiReceiver() throws {
        struct RejectingStore: TokenStoring {
            func loadToken() -> String? { UUID().uuidString }
            func saveToken(_ token: String) throws { throw KeychainError.unhandledStatus(errSecNotAvailable) }
        }
        let store = SettingsStore(userDefaults: defaults, tokenStore: RejectingStore())
        store.localReceiver = try XCTUnwrap(LocalReceiver(
            host: "example-host.local", port: 443, fingerprint: String(repeating: "a", count: 64)
        ))
        XCTAssertThrowsError(try store.saveManualToken(UUID().uuidString))
        XCTAssertNotNil(store.localReceiver)
    }

    @MainActor
    func testARightAnswerIsRememberedUntilTheTokenIsSavedAgain() throws {
        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore)
        let first = UUID().uuidString
        try store.saveToken(first)
        XCTAssertEqual(store.pairedToken.value, first)
        XCTAssertFalse(store.pairedToken.wasAnswered)

        store.pairedToken.rememberAnswer()
        XCTAssertTrue(SettingsStore(userDefaults: defaults, tokenStore: tokenStore).pairedToken.wasAnswered)
        XCTAssertFalse(try store.saveManualToken(" \(first) "))
        XCTAssertTrue(store.pairedToken.wasAnswered)

        try store.saveToken(first)
        XCTAssertFalse(store.pairedToken.wasAnswered)
        store.pairedToken.rememberAnswer()
        _ = try store.saveManualToken(UUID().uuidString)
        XCTAssertFalse(store.pairedToken.wasAnswered)
    }

    @MainActor
    func testAnAnswerForAnEarlierPairingIsNotRemembered() throws {
        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore)
        try store.saveToken(UUID().uuidString)
        let earlier = store.pairedToken
        try store.saveToken(UUID().uuidString)

        earlier.rememberAnswer()

        XCTAssertFalse(store.pairedToken.wasAnswered)
    }

    func testUnsentClipsSurviveDataContainerMove() {
        let oldRecordings = URL(fileURLWithPath: "/containers/OLD-UUID/Library/Application Support/VoiceForTerminal/Recordings", isDirectory: true)
        let newRecordings = URL(fileURLWithPath: "/containers/NEW-UUID/Library/Application Support/VoiceForTerminal/Recordings", isDirectory: true)

        let beforeUpdate = SettingsStore(userDefaults: defaults, tokenStore: tokenStore, recordingsDirectory: oldRecordings)
        XCTAssertTrue(beforeUpdate.unsentClips.isEmpty)
        let clip = UnsentClip(fileName: "dictation-1.m4a", language: .turkish, savedAt: Date(timeIntervalSince1970: 1_000))
        beforeUpdate.unsentClips = [clip]

        let afterUpdate = SettingsStore(userDefaults: defaults, tokenStore: tokenStore, recordingsDirectory: newRecordings)
        XCTAssertEqual(afterUpdate.unsentClips, [clip])
        XCTAssertEqual(
            afterUpdate.fileURL(for: clip).path,
            newRecordings.appendingPathComponent("dictation-1.m4a").path
        )

        afterUpdate.unsentClips = []
        XCTAssertTrue(afterUpdate.unsentClips.isEmpty)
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

    func testEveryUnsentClipKeepsItsOwnLanguageAndSaveTimeAcrossReloads() {
        let recordings = URL(fileURLWithPath: "/containers/APP/Recordings", isDirectory: true)
        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore, recordingsDirectory: recordings)
        let first = UnsentClip(fileName: "dictation-1.m4a", language: .turkish, savedAt: Date(timeIntervalSince1970: 1_000))
        let second = UnsentClip(fileName: "dictation-2.m4a", language: .auto, savedAt: Date(timeIntervalSince1970: 2_000))
        store.unsentClips = [first, second]

        let reloaded = SettingsStore(userDefaults: defaults, tokenStore: tokenStore, recordingsDirectory: recordings)
        XCTAssertEqual(reloaded.unsentClips, [first, second])
        XCTAssertEqual(reloaded.language, .auto)
    }

    func testUnsentClipExpiresAfterOneHour() {
        let clip = UnsentClip(fileName: "dictation-1.m4a", language: .auto, savedAt: Date(timeIntervalSince1970: 1_000))
        XCTAssertFalse(clip.isExpired(at: Date(timeIntervalSince1970: 1_000 + 3_599)))
        XCTAssertTrue(clip.isExpired(at: Date(timeIntervalSince1970: 1_000 + 3_600)))
    }

    func testSingleClipFromEarlierVersionMovesToTheList() {
        defaults.set("dictation-1.m4a", forKey: "voice-for-terminal.pendingRecordingFileName")
        defaults.set("tr", forKey: "voice-for-terminal.pendingRecordingLanguage")

        let store = SettingsStore(userDefaults: defaults, tokenStore: tokenStore)
        XCTAssertEqual(store.unsentClips.map(\.fileName), ["dictation-1.m4a"])
        XCTAssertEqual(store.unsentClips.map(\.language), [.turkish])
        XCTAssertNil(defaults.string(forKey: "voice-for-terminal.pendingRecordingFileName"))
        XCTAssertNil(defaults.string(forKey: "voice-for-terminal.pendingRecordingLanguage"))

        let savedAt = store.unsentClips[0].savedAt
        XCTAssertEqual(SettingsStore(userDefaults: defaults, tokenStore: tokenStore).unsentClips[0].savedAt, savedAt)
    }

    func testKeychainTokenStoreRoundTripsWithAfterFirstUnlockAccessibility() throws {
        let keychain = KeychainTokenStore(service: "VoiceForTerminalTests.\(UUID().uuidString)", account: "token")
        defer { try? keychain.deleteToken() }

        XCTAssertNil(try keychain.loadToken())

        let first = UUID().uuidString
        let second = UUID().uuidString
        try keychain.saveToken("  \(first) \n")
        XCTAssertEqual(try keychain.loadToken(), first)

        try keychain.saveToken(second)
        XCTAssertEqual(try keychain.loadToken(), second)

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
        XCTAssertNil(try keychain.loadToken())
    }
}
