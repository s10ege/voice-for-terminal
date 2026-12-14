import Foundation

/// Parsed payload from a `voicebridge://pair?url=...&token=...` QR code link.
struct PairingRequest: Equatable, Identifiable, CustomStringConvertible, CustomDebugStringConvertible {
    let id: UUID
    let baseURL: URL
    let token: String

    init(id: UUID = UUID(), baseURL: URL, token: String) {
        self.id = id
        self.baseURL = baseURL
        self.token = token
    }

    var displayServerAddress: String {
        baseURL.absoluteString
    }

    var description: String {
        "PairingRequest(baseURL: \(baseURL.absoluteString), token: <redacted>)"
    }

    var debugDescription: String {
        description
    }

    static func == (lhs: PairingRequest, rhs: PairingRequest) -> Bool {
        lhs.baseURL == rhs.baseURL && lhs.token == rhs.token
    }
}

/// Supported custom URL scheme routes for `voicebridge://`.
enum AppURLRoute: Equatable {
    case dictate
    case pair(PairingRequest)
    case invalidPair(String)
    case unsupported

    static let scheme = "voicebridge"
    static let dictateURL = URL(string: "voicebridge://dictate")!

    static let missingPairURLMessage = "Pairing link is missing a server URL."
    static let invalidPairURLMessage = "Pairing link must use a valid https:// server URL."
    static let missingPairTokenMessage = "Pairing link is missing a bearer token."

    static func parse(_ url: URL) -> AppURLRoute {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              components.scheme?.lowercased() == Self.scheme
        else {
            return .unsupported
        }

        let host = components.host?.lowercased() ?? ""
        let trimmedPath = components.path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))

        guard trimmedPath.isEmpty else {
            return .unsupported
        }

        switch host {
        case "dictate":
            return .dictate
        case "pair":
            return parsePair(queryItems: components.queryItems ?? [])
        default:
            return .unsupported
        }
    }

    private static func parsePair(queryItems: [URLQueryItem]) -> AppURLRoute {
        let rawURL = queryItems.first(where: { $0.name == "url" })?.value?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !rawURL.isEmpty else {
            return .invalidPair(missingPairURLMessage)
        }

        guard let normalizedURL = SettingsStore.normalizeBaseURL(rawURL) else {
            return .invalidPair(invalidPairURLMessage)
        }

        let rawToken = queryItems.first(where: { $0.name == "token" })?.value?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !rawToken.isEmpty else {
            return .invalidPair(missingPairTokenMessage)
        }

        return .pair(PairingRequest(baseURL: normalizedURL, token: rawToken))
    }
}
