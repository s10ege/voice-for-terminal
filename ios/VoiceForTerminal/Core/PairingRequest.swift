import Foundation

/// Receiver URL and bearer token read from the laptop's pairing QR code, whose text is
/// `{"v":1,"url":"https://<laptop>.<tailnet>.ts.net","token":"<token>"}`.
struct PairingRequest: CustomStringConvertible, CustomDebugStringConvertible {
    let baseURL: URL
    let token: String

    private init(baseURL: URL, token: String) {
        self.baseURL = baseURL
        self.token = token
    }

    static let invalidCodeMessage = "That QR code is not a /voice for terminal pairing code."

    private struct Payload: Decodable {
        let v: Int
        let url: String
        let token: String
    }

    static func parse(_ scannedCode: String) -> PairingRequest? {
        guard let payload = try? JSONDecoder().decode(Payload.self, from: Data(scannedCode.utf8)),
              payload.v == 1,
              let baseURL = SettingsStore.normalizeBaseURL(payload.url)
        else {
            return nil
        }
        let token = payload.token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !token.isEmpty else {
            return nil
        }
        return PairingRequest(baseURL: baseURL, token: token)
    }

    var displayServerAddress: String {
        guard let host = baseURL.host() else {
            return baseURL.absoluteString
        }
        if let port = baseURL.port {
            return "\(host):\(port)"
        }
        return host
    }

    var description: String {
        "PairingRequest(baseURL: \(baseURL.absoluteString), token: <redacted>)"
    }

    var debugDescription: String {
        description
    }
}
