import Foundation

enum DictationLanguage: String, CaseIterable, Identifiable, Sendable {
    case auto
    case turkish = "tr"
    case english = "en"

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .auto:
            return "Auto"
        case .turkish:
            return "Turkish"
        case .english:
            return "English"
        }
    }

    /// ISO 639-1 code sent in `X-Voice-For-Terminal-Language`, or `nil` for Auto (omit header).
    var headerValue: String? {
        switch self {
        case .auto:
            return nil
        case .turkish:
            return "tr"
        case .english:
            return "en"
        }
    }
}

/// Persists base URL, language choice, and pending-recording file name and language in UserDefaults
/// and the bearer token in Keychain (accessible after first unlock).
final class SettingsStore: @unchecked Sendable {
    private enum Keys {
        static let baseURL = "voice-for-terminal.baseURL"
        static let pendingRecordingFileName = "voice-for-terminal.pendingRecordingFileName"
        static let language = "voice-for-terminal.language"
        static let pendingRecordingLanguage = "voice-for-terminal.pendingRecordingLanguage"
    }

    static let shared = SettingsStore()

    private let userDefaults: UserDefaults
    private let tokenStore: TokenStoring
    private let recordingsDirectory: URL

    init(
        userDefaults: UserDefaults = .standard,
        tokenStore: TokenStoring = KeychainTokenStore(),
        recordingsDirectory: URL = AudioRecorder.recordingsDirectory
    ) {
        self.userDefaults = userDefaults
        self.tokenStore = tokenStore
        self.recordingsDirectory = recordingsDirectory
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

    var language: DictationLanguage {
        get { storedLanguage(forKey: Keys.language) }
        set { storeLanguage(newValue, forKey: Keys.language) }
    }

    var pendingRecordingLanguage: DictationLanguage {
        get { storedLanguage(forKey: Keys.pendingRecordingLanguage) }
        set { storeLanguage(newValue, forKey: Keys.pendingRecordingLanguage) }
    }

    var pendingRecordingURL: URL? {
        get {
            guard let fileName = userDefaults.string(forKey: Keys.pendingRecordingFileName), !fileName.isEmpty else {
                return nil
            }
            return recordingsDirectory.appendingPathComponent(fileName)
        }
        set {
            if let url = newValue {
                userDefaults.set(url.lastPathComponent, forKey: Keys.pendingRecordingFileName)
            } else {
                userDefaults.removeObject(forKey: Keys.pendingRecordingFileName)
                userDefaults.removeObject(forKey: Keys.pendingRecordingLanguage)
            }
        }
    }

    private func storedLanguage(forKey key: String) -> DictationLanguage {
        guard let raw = userDefaults.string(forKey: key),
              let parsed = DictationLanguage(rawValue: raw)
        else {
            return .auto
        }
        return parsed
    }

    private func storeLanguage(_ language: DictationLanguage, forKey key: String) {
        if language == .auto {
            userDefaults.removeObject(forKey: key)
        } else {
            userDefaults.set(language.rawValue, forKey: key)
        }
    }

    func loadToken() -> String {
        tokenStore.loadToken() ?? ""
    }

    func saveToken(_ token: String) throws {
        try tokenStore.saveToken(token)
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
              let host = components.host,
              !host.isEmpty,
              components.user == nil,
              components.password == nil,
              components.query == nil,
              components.fragment == nil,
              scheme == "https" || (scheme == "http" && host.lowercased() == "localhost"),
              let url = components.url
        else {
            return nil
        }
        return url
    }
}
