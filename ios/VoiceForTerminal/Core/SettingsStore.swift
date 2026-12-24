import Foundation

enum DictationLanguage: String, CaseIterable, Identifiable, Codable, Sendable {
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

/// A recording kept because it was not sent yet: its file name, the language chosen when it was
/// recorded, when it was saved (an Unsent Clip is deleted one hour after that), and why the last try failed.
struct UnsentClip: Codable, Equatable, Identifiable, Sendable {
    static let lifetime: TimeInterval = 60 * 60

    let fileName: String
    let language: DictationLanguage
    let savedAt: Date
    var failure: String?

    var id: String { fileName }

    func isExpired(at now: Date) -> Bool {
        now.timeIntervalSince(savedAt) >= Self.lifetime
    }
}

/// Persists the Tailscale base URL, the paired same-Wi-Fi receiver, whether the Receiver of this Pairing
/// has shown that it is the paired one, language choice, and the Unsent Clips (file name, language, save
/// time) in UserDefaults and the bearer token in Keychain (accessible after first unlock).
final class SettingsStore: @unchecked Sendable {
    private enum Keys {
        static let baseURL = "voice-for-terminal.baseURL"
        static let localHost = "voice-for-terminal.localHost"
        static let localPort = "voice-for-terminal.localPort"
        static let localFingerprint = "voice-for-terminal.localFingerprint"
        static let receiverAnswered = "voice-for-terminal.receiverAnswered"
        static let unsentClips = "voice-for-terminal.unsentClips"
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
            #if DEBUG
            LaunchTrace.log("write url='\(trimmed)'")
            #endif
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

    /// The laptop on the same Wi-Fi, from a version 2 pairing code.
    var localReceiver: LocalReceiver? {
        get {
            guard let host = userDefaults.string(forKey: Keys.localHost),
                  let fingerprint = userDefaults.string(forKey: Keys.localFingerprint)
            else {
                return nil
            }
            return LocalReceiver(
                host: host,
                port: userDefaults.integer(forKey: Keys.localPort),
                fingerprint: fingerprint
            )
        }
        set {
            if let newValue {
                userDefaults.set(newValue.host, forKey: Keys.localHost)
                userDefaults.set(newValue.port, forKey: Keys.localPort)
                userDefaults.set(newValue.fingerprint, forKey: Keys.localFingerprint)
            } else {
                userDefaults.removeObject(forKey: Keys.localHost)
                userDefaults.removeObject(forKey: Keys.localPort)
                userDefaults.removeObject(forKey: Keys.localFingerprint)
            }
        }
    }

    var receiverEndpoints: ReceiverEndpoints {
        ReceiverEndpoints(local: localReceiver, tailscaleURL: resolvedBaseURL)
    }

    var language: DictationLanguage {
        get { storedLanguage(forKey: Keys.language) }
        set { storeLanguage(newValue, forKey: Keys.language) }
    }

    /// Every Unsent Clip, oldest first. A clip saved by a version that kept only one is migrated on first read.
    var unsentClips: [UnsentClip] {
        get {
            if let data = userDefaults.data(forKey: Keys.unsentClips),
               let clips = Self.decodeUnsentClips(data) {
                return clips
            }
            guard let fileName = userDefaults.string(forKey: Keys.pendingRecordingFileName), !fileName.isEmpty else {
                return []
            }
            let migrated = [UnsentClip(
                fileName: fileName,
                language: storedLanguage(forKey: Keys.pendingRecordingLanguage),
                savedAt: Date()
            )]
            unsentClips = migrated
            return migrated
        }
        set {
            userDefaults.removeObject(forKey: Keys.pendingRecordingFileName)
            userDefaults.removeObject(forKey: Keys.pendingRecordingLanguage)
            if let data = try? JSONEncoder().encode(newValue) {
                userDefaults.set(data, forKey: Keys.unsentClips)
            }
        }
    }

    func fileURL(for clip: UnsentClip) -> URL {
        recordingsDirectory.appendingPathComponent(clip.fileName)
    }

    /// Deletes dictation recordings left by an earlier launch that are not on the Unsent Clip list.
    /// Call only at launch, before a recording can start: a recording in progress is not listed yet.
    func removeUnlistedRecordings() {
        if let data = userDefaults.data(forKey: Keys.unsentClips), Self.decodeUnsentClips(data) == nil {
            return
        }
        let listed = Set(unsentClips.map(\.fileName))
        let files = (try? FileManager.default.contentsOfDirectory(
            at: recordingsDirectory,
            includingPropertiesForKeys: nil
        )) ?? []
        for file in files where file.pathExtension == "m4a"
            && file.lastPathComponent.hasPrefix("dictation-")
            && !listed.contains(file.lastPathComponent) {
            try? FileManager.default.removeItem(at: file)
        }
    }

    private static func decodeUnsentClips(_ data: Data) -> [UnsentClip]? {
        try? JSONDecoder().decode([UnsentClip].self, from: data)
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
        (try? tokenStore.loadToken()) ?? ""
    }

    /// The token, and what the app remembers about the Receiver of this Pairing.
    var pairedToken: PairedToken {
        let token = loadToken()
        return PairedToken(
            value: token,
            wasAnswered: !token.isEmpty && userDefaults.bool(forKey: Keys.receiverAnswered)
        ) { [self] in
            // A new Pairing can be saved while the answer is on its way.
            guard loadToken() == token else { return }
            userDefaults.set(true, forKey: Keys.receiverAnswered)
        }
    }

    /// A saved token is a new Pairing: its Receiver has not answered yet.
    func saveToken(_ token: String) throws {
        #if DEBUG
        LaunchTrace.log("write token empty=\(token.isEmpty)")
        #endif
        try tokenStore.saveToken(token)
        userDefaults.removeObject(forKey: Keys.receiverAnswered)
    }

    /// A scanned code supplies its own route. A manual edit must invalidate the old one.
    func saveManualToken(_ token: String) throws -> Bool {
        let trimmed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        let previous = try tokenStore.loadToken() ?? ""
        guard previous != trimmed else { return false }
        try saveToken(trimmed)
        guard localReceiver != nil else { return false }
        localReceiver = nil
        return true
    }

    var isConfigured: Bool {
        (try? checkConfiguration()) == true
    }

    func checkConfiguration() throws -> Bool {
        let token = try tokenStore.loadToken() ?? ""
        return !receiverEndpoints.isEmpty && !token.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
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

/// The Bearer token field: what is typed replaces the saved token only after a tap on Save Token.
struct TokenDraft {
    var text: String
    private(set) var savedToken: String

    init(savedToken: String = "") {
        text = savedToken
        self.savedToken = savedToken
    }

    var isUnsaved: Bool {
        text.trimmingCharacters(in: .whitespacesAndNewlines) != savedToken
    }

    mutating func undo() {
        text = savedToken
    }

    /// Returns true when the saved token changed and the same-Wi-Fi receiver was removed with it.
    mutating func save(to store: SettingsStore) throws -> Bool {
        let removedWiFiReceiver = try store.saveManualToken(text)
        self = TokenDraft(savedToken: store.loadToken())
        return removedWiFiReceiver
    }
}
