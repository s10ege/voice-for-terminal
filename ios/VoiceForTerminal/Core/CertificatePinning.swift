import CryptoKit
import Foundation
import Security

/// Thrown by `PinnedURLSessionTransport` when the server presents any certificate other than the paired one.
enum CertificatePinningError: Error, Equatable {
    case mismatch
}

enum CertificatePin {
    /// Lowercase hex SHA-256 of a DER-encoded certificate, the same form the laptop puts in the pairing code.
    static func fingerprint(ofDER data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    /// True only when the server's leaf certificate is exactly the one with `expectedFingerprint`.
    static func matches(_ trust: SecTrust, expectedFingerprint: String) -> Bool {
        guard let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate],
              let leaf = chain.first
        else {
            return false
        }
        return fingerprint(ofDER: SecCertificateCopyData(leaf) as Data) == expectedFingerprint.lowercased()
    }
}

/// Accepts the server's certificate only when it matches the pinned fingerprint. System trust is not
/// consulted: the laptop's certificate is self-signed and identified by the pairing code alone.
final class PinnedSessionDelegate: NSObject, URLSessionDelegate, @unchecked Sendable {
    private let expectedFingerprint: String
    private let lock = NSLock()
    private var rejected = false

    init(expectedFingerprint: String) {
        self.expectedFingerprint = expectedFingerprint
    }

    var didReject: Bool {
        lock.withLock { rejected }
    }

    func urlSession(
        _ session: URLSession,
        didReceive challenge: URLAuthenticationChallenge
    ) async -> (URLSession.AuthChallengeDisposition, URLCredential?) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              let trust = challenge.protectionSpace.serverTrust,
              CertificatePin.matches(trust, expectedFingerprint: expectedFingerprint)
        else {
            lock.withLock { rejected = true }
            return (.cancelAuthenticationChallenge, nil)
        }
        return (.useCredential, URLCredential(trust: trust))
    }
}

/// HTTPS transport for the same-Wi-Fi receiver. Every request gets its own session so a changed
/// certificate can never ride on an earlier connection, and there is no fallback to system trust or plain HTTP.
struct PinnedURLSessionTransport: HTTPTransport {
    let expectedFingerprint: String
    var waitsForLocalNetwork = false

    /// While iOS asks for Local Network, it can refuse the connection that caused the question. Waiting for
    /// connectivity tries again after the answer; twice the time leaves room to read the question.
    func configuration(for request: URLRequest) -> URLSessionConfiguration {
        let configuration = URLSessionConfiguration.ephemeral
        if waitsForLocalNetwork {
            configuration.waitsForConnectivity = true
            configuration.timeoutIntervalForResource = 2 * request.timeoutInterval
        }
        return configuration
    }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        let delegate = PinnedSessionDelegate(expectedFingerprint: expectedFingerprint)
        let session = URLSession(configuration: configuration(for: request), delegate: delegate, delegateQueue: nil)
        defer { session.finishTasksAndInvalidate() }
        let progress = UploadProgress()
        do {
            return try await session.data(for: request, delegate: progress)
        } catch {
            if delegate.didReject {
                throw CertificatePinningError.mismatch
            }
            throw progress.explain(error, sending: request.httpBody)
        }
    }
}
