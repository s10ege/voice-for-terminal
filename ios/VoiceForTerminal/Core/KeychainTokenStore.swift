import Foundation
import Security

protocol TokenStoring: Sendable {
    func loadToken() throws -> String?
    func saveToken(_ token: String) throws
}

enum KeychainError: Error, Equatable, LocalizedError {
    case unhandledStatus(OSStatus)

    var errorDescription: String? {
        switch self {
        case .unhandledStatus(let status):
            return "Keychain error (status \(status))."
        }
    }
}

/// Stores the bearer token in the Keychain with `kSecAttrAccessibleAfterFirstUnlock`
/// so lock-screen App Intents can read it while the iPhone is locked.
struct KeychainTokenStore: TokenStoring {
    let service: String
    let account: String

    init(
        service: String = Bundle.main.bundleIdentifier ?? "com.example.voice-for-terminal",
        account: String = "dictation-bearer-token"
    ) {
        self.service = service
        self.account = account
    }

    func makeLookupQuery() -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
    }

    func makeAddQuery(data: Data) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlock,
            kSecValueData as String: data,
        ]
    }

    func makeDeleteQuery() -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
    }

    func loadToken() throws -> String? {
        var result: AnyObject?
        let status = SecItemCopyMatching(makeLookupQuery() as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess else { throw KeychainError.unhandledStatus(status) }
        guard let data = result as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    func saveToken(_ token: String) throws {
        let trimmed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            try deleteToken()
            return
        }

        try deleteToken()

        guard let data = trimmed.data(using: .utf8) else {
            return
        }
        let status = SecItemAdd(makeAddQuery(data: data) as CFDictionary, nil)
        guard status == errSecSuccess else {
            throw KeychainError.unhandledStatus(status)
        }
    }

    func deleteToken() throws {
        let status = SecItemDelete(makeDeleteQuery() as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw KeychainError.unhandledStatus(status)
        }
    }
}
