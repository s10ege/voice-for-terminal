import Foundation

/// The laptop on the same Wi-Fi: reached by its local name (resolved fresh on every connection,
/// so a changed IP address needs no re-pairing) over HTTPS with its certificate pinned.
struct LocalReceiver: Equatable, Sendable {
    let host: String
    let port: Int
    /// Lowercase hex SHA-256 of the laptop's DER certificate.
    let fingerprint: String
    let baseURL: URL

    init?(host rawHost: String, port: Int, fingerprint rawFingerprint: String) {
        let host = rawHost.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let fingerprint = rawFingerprint.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard Self.isLocalName(host),
              (1...65535).contains(port),
              fingerprint.count == 64,
              fingerprint.allSatisfy(\.isHexDigit)
        else {
            return nil
        }
        var components = URLComponents()
        components.scheme = "https"
        components.host = host
        components.port = port
        guard let baseURL = components.url else {
            return nil
        }
        self.host = host
        self.port = port
        self.fingerprint = fingerprint
        self.baseURL = baseURL
    }

    var displayAddress: String {
        "\(host):\(port)"
    }

    /// A multicast DNS name such as `vft-1a2b3c4d.local`: letters, digits and hyphens only.
    private static func isLocalName(_ host: String) -> Bool {
        guard host.hasSuffix(".local"), host.count <= 253 else {
            return false
        }
        let labels = host.split(separator: ".", omittingEmptySubsequences: false)
        return labels.count >= 2 && labels.allSatisfy { label in
            !label.isEmpty
                && label.count <= 63
                && !label.hasPrefix("-")
                && !label.hasSuffix("-")
                && label.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-") }
        }
    }
}

/// Where the laptop can be reached, in the order the app tries: same Wi-Fi first, then Tailscale.
struct ReceiverEndpoints: Equatable, Sendable {
    var local: LocalReceiver?
    var tailscaleURL: URL?

    var isEmpty: Bool {
        local == nil && tailscaleURL == nil
    }
}

enum ReceiverPath: Equatable, Sendable {
    case localNetwork
    case tailscale

    var displayName: String {
        switch self {
        case .localNetwork:
            return "Wi-Fi"
        case .tailscale:
            return "Tailscale"
        }
    }
}
