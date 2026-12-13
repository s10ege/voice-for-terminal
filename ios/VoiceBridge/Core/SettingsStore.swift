import Foundation

/// Persists base URL and pending-recording path in shared App Group UserDefaults
/// and the bearer token in Keychain (accessible after first unlock).
final class SettingsStore: @unchecked Sendable {
    private enum Keys {
        static let baseURL = "voicebridge.baseURL"
        static let pendingRecordingPath = "voicebridge.pendingRecordingPath"
    }

    static let shared = SettingsStore()

    private let userDefaults: UserDefaults
    private let tokenStore: TokenStoring

    init(
        userDefaults: UserDefaults? = nil,
        tokenStore: TokenStoring = KeychainTokenStore()
    ) {
        if let userDefaults {
            self.userDefaults = userDefaults
        } else {
            let groupID = Bundle.main.object(forInfoDictionaryKey: "VoiceBridgeAppGroup") as? String
            if let groupID, !groupID.isEmpty, let sharedDefaults = UserDefaults(suiteName: groupID) {
                self.userDefaults = sharedDefaults
            } else {
                self.userDefaults = .standard
            }
        }
        self.tokenStore = tokenStore
    }

    var baseURLString: String {
        get { userDefaults.string(forKey: Keys.baseURL) ?? "" }
        set {
            let trimmed = newValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty {
                userDefaults.removeObject(forKey: Keys.baseURL)
            } else {
                userDefaults.set(trimmed, forKey: Keys.baseURL)
            }
        }
    }

    var resolvedBaseURL: URL? {
        Self.normalizeBaseURL(baseURLString)
    }

    var pendingRecordingURL: URL? {
        get {
            guard let path = userDefaults.string(forKey: Keys.pendingRecordingPath), !path.isEmpty else {
                return nil
            }
            return URL(fileURLWithPath: path)
        }
        set {
            if let url = newValue {
                userDefaults.set(url.path, forKey: Keys.pendingRecordingPath)
            } else {
                userDefaults.removeObject(forKey: Keys.pendingRecordingPath)
            }
        }
    }

    func loadToken() -> String {
        tokenStore.loadToken() ?? ""
    }

    func saveToken(_ token: String) throws {
        try tokenStore.saveToken(token)
    }

    func clearToken() throws {
        try tokenStore.deleteToken()
    }

    var isConfigured: Bool {
        resolvedBaseURL != nil && !loadToken().trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    static func normalizeBaseURL(_ raw: String) -> URL? {
        var trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while trimmed.hasSuffix("/") {
            trimmed.removeLast()
        }
        guard !trimmed.isEmpty,
              let components = URLComponents(string: trimmed),
              let scheme = components.scheme?.lowercased(),
              scheme == "https" || scheme == "http",
              let host = components.host,
              !host.isEmpty,
              let url = components.url
        else {
            return nil
        }
        return url
    }
}
