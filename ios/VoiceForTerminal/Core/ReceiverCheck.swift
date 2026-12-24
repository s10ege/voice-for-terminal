import CryptoKit
import Foundation

/// The token of the current Pairing, and whether its Receiver has shown before that it has this token too.
struct PairedToken: Sendable {
    let value: String
    /// From then on, nothing is sent without a right answer.
    let wasAnswered: Bool
    let rememberAnswer: @MainActor @Sendable () -> Void
}

/// A new random value for one `/health` request. Only a Receiver with the token of the Pairing knows the
/// right answer to it, and that answer is good for this value and this host name only.
struct ReceiverChallenge: Sendable {
    static let headerField = "X-Voice-For-Terminal-Challenge"
    private static let label = "voice-for-terminal paired receiver v1"

    let value: String

    init(value: String = Data((0..<32).map { _ in UInt8.random(in: .min ... .max) }).base64EncodedString()) {
        self.value = value
    }

    func isAnswered(by answer: String?, from baseURL: URL, token: String) -> Bool {
        guard !token.isEmpty,
              let answer = answer.flatMap({ Data(base64Encoded: $0) }),
              let host = URLComponents(url: baseURL, resolvingAgainstBaseURL: false)?.encodedHost?.lowercased()
        else {
            return false
        }
        // CryptoKit compares in constant time.
        return HMAC<SHA256>.isValidAuthenticationCode(
            answer,
            authenticating: Data("\(Self.label)\n\(value)\n\(host)".utf8),
            using: SymmetricKey(data: Data(token.utf8))
        )
    }
}
