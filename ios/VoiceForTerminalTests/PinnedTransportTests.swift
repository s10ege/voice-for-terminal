import Foundation
import Network
import Security
import XCTest
@testable import VoiceForTerminal

/// A Receiver on this computer with a throwaway certificate, made only for these tests.
private final class TLSReceiver: @unchecked Sendable {
    static let fingerprint = "e039e0227f6eaa2ae0e219172a9a93c0d7ba8f6e0978f447d06c3640b7ab6086"
    private static let identity = "MIIDqgIBAzCCA3AGCSqGSIb3DQEHAaCCA2EEggNdMIIDWTCCAk8GCSqGSIb3DQEHBqCCAkAwggI8AgEAMIICNQYJKoZIhvcNAQcBMBwGCiqGSIb3DQEMAQMwDgQIYn5rh7yQr1wCAggAgIICCFvRDKYgtmw5Ek/H2gMQFpvd8Gx518B3g6j9PUWqoNWb7EoTiThA9W2mpPVbWDklv5WCJVDCe/NHAdBQSVzPN9Ia5Ppv+agkYK7BpnwjRD1c5O/wsWIwFWMqmRDAH7fiLRa8auDfq5SfzRq3wTtl4kHxSaYkFBOeDzjWdGO/Sk5Aa7EJ9vl4CVWOS7owSCAZu6t2JTIuPWRbfn1DiF4dLIpBP+QievF0ev5CLG/5sJpoyoYpB9Zs0PiXVDYQVOTGNzpcqYpxNW3ViW+FNnJ8T+uoYxFcqzM4qQxF5BDRPVPpaSAmqtkfdT5w0Co4SaFZZNMt2tPCH6BvQj6BbpA5dvvTJmFPFRvQRsut82fgXs11aW7fyTYoVh+o/n/1YCE2P0E3RY9fe+kINIU/JoKBPG2JwiZKyxrtYPquZokG9qt0xRr7q3BJe5BhQlv8jea7vQ1+EIXHjtOl/llwNluttjj8q0+s7cds/lAgxpn15kA4rLASt4yG12yep1HHxk/doTUxe1mczeA0sBpxpUhB7GKBOGABcjoycdDKZP/e0huO6dfnLboYJz1jjC13o1RD8YhGt5pIBFJkSWlGOnW3gzieLsdp/afWhDMYAytVZH6YO5XN23VYgB6q6ip/+Mo+Clp+pPTlDqilDvqIVmUQVZHDzGtvx+ZyieHWGPHxmlG1I+j8WI/YqDMwggECBgkqhkiG9w0BBwGggfQEgfEwge4wgesGCyqGSIb3DQEMCgECoIG0MIGxMBwGCiqGSIb3DQEMAQMwDgQIn+m24QF3v2ICAggABIGQBxRMD0KUhVEU5jG0px/UYQCoLbj4nZQ7nb2EhvLOd3CfYuq06K0NvjGws9atWm7UJWKSpdRJ0AUn3OzNmjUzCbjjomp944/aXCyKyjkQzbwmLy9LzXgRCiooOATdFRAV21LW7XEFZaEaq7k3i0VDU7IPtH7g7YNaZ0ALRDQ4Eotcpt5o09sUMMKpdUfgvXupMSUwIwYJKoZIhvcNAQkVMRYEFKVy6R4qFz9a4L/WjixpZk40GYZJMDEwITAJBgUrDgMCGgUABBRAfjNBRlhGA9TLt5uHpMnlkK9IvgQIPpok2TQaVbgCAggA"

    private let listener: NWListener
    private let answer: Data?

    /// Without `answer` it takes the request and stays silent.
    init(answer: String?) throws {
        let data = try XCTUnwrap(Data(base64Encoded: Self.identity))
        var items: CFArray?
        let options = [kSecImportExportPassphrase as String: "test"] as CFDictionary
        XCTAssertEqual(SecPKCS12Import(data as CFData, options, &items), errSecSuccess)
        let first = try XCTUnwrap((items as? [[String: Any]])?.first?[kSecImportItemIdentity as String])
        let identity = try XCTUnwrap(sec_identity_create(first as! SecIdentity))
        let tls = NWProtocolTLS.Options()
        sec_protocol_options_set_local_identity(tls.securityProtocolOptions, identity)
        listener = try NWListener(using: NWParameters(tls: tls), on: .any)
        self.answer = answer.map {
            Data("HTTP/1.1 200 OK\r\nContent-Length: \($0.utf8.count)\r\n\r\n\($0)".utf8)
        }
    }

    func start() async throws -> URL {
        listener.newConnectionHandler = { [self] connection in
            connection.start(queue: .global())
            receive(on: connection, clip: Data())
        }
        listener.start(queue: .global())
        let deadline = Date().addingTimeInterval(30)
        while listener.port?.rawValue ?? 0 == 0, Date() < deadline {
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        let port = try XCTUnwrap(listener.port?.rawValue)
        return try XCTUnwrap(URL(string: "https://localhost:\(port)"))
    }

    func stop() {
        listener.cancel()
    }

    private func receive(on connection: NWConnection, clip: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { [self] data, _, isComplete, error in
            guard let data, !isComplete, error == nil else { return connection.cancel() }
            var received = clip + data
            if received.starts(with: Data("GET /health".utf8)), received.range(of: Data("\r\n\r\n".utf8)) != nil {
                let health = "HTTP/1.1 200 OK\r\nContent-Length: 11\r\n\r\n{\"ok\":true}"
                connection.send(content: Data(health.utf8), completion: .idempotent)
                received = Data()
            }
            if let answer, received.range(of: PinnedTransportTests.clip) != nil {
                connection.send(content: answer, completion: .idempotent)
            }
            receive(on: connection, clip: received)
        }
    }
}

/// The same-Wi-Fi connection over real TLS: the certificate check has to run on every upload.
final class PinnedTransportTests: XCTestCase {
    fileprivate static let clip = Data("the whole clip".utf8)

    private func upload(to receiver: TLSReceiver, fingerprint: String, answerTimeout: TimeInterval) async throws -> String {
        let url = try await receiver.start()
        defer { receiver.stop() }
        let client = DictationClient(
            transport: PinnedURLSessionTransport(expectedFingerprint: fingerprint),
            dictateTimeout: answerTimeout
        )
        return try await client.uploadAudioData(
            Self.clip,
            endpoints: ReceiverEndpoints(tailscaleURL: url),
            token: "tok"
        )
    }

    func testThePairedCertificateIsAccepted() async throws {
        let receiver = try TLSReceiver(answer: #"{"text":"merhaba","pasted":true}"#)
        let text = try await upload(to: receiver, fingerprint: TLSReceiver.fingerprint, answerTimeout: 60)
        XCTAssertEqual(text, "merhaba")
    }

    func testAnotherCertificateIsRejected() async throws {
        let receiver = try TLSReceiver(answer: #"{"text":"merhaba","pasted":true}"#)
        do {
            _ = try await upload(to: receiver, fingerprint: String(repeating: "ab", count: 32), answerTimeout: 60)
            XCTFail("Expected a certificate mismatch")
        } catch {
            XCTAssertEqual(error as? DictationClientError, .certificateMismatch)
        }
    }

    func testOnlyTheConnectionTestWaitsWhileIOSAsksForLocalNetwork() {
        var request = URLRequest(url: URL(string: "https://example-host.local:8766/health")!)
        request.timeoutInterval = 10
        let test = PinnedURLSessionTransport(expectedFingerprint: "", waitsForLocalNetwork: true)
        XCTAssertTrue(test.configuration(for: request).waitsForConnectivity)
        // A Receiver that cannot be reached still ends the test.
        XCTAssertEqual(test.configuration(for: request).timeoutIntervalForResource, 20)

        let upload = PinnedURLSessionTransport(expectedFingerprint: "")
        XCTAssertFalse(upload.configuration(for: request).waitsForConnectivity)
    }

    @MainActor
    func testTheAppUsesTheWaitingConnectionTestAndUploadsWithoutWaiting() throws {
        let local = try XCTUnwrap(LocalReceiver(
            host: "example-host.local", port: 8766, fingerprint: String(repeating: "ab", count: 32)
        ))
        let settings = SettingsView(coordinator: DictationCoordinator(observeAudioInterruptions: false))
        let test = try XCTUnwrap(settings.client.pinnedTransport(local) as? PinnedURLSessionTransport)
        XCTAssertTrue(test.waitsForLocalNetwork)
        XCTAssertEqual(test.expectedFingerprint, local.fingerprint)

        let upload = try XCTUnwrap(DictationClient().pinnedTransport(local) as? PinnedURLSessionTransport)
        XCTAssertFalse(upload.waitsForLocalNetwork)
    }

    func testNoAnswerFromThePairedReceiverIsNotReportedAsUnreachable() async throws {
        let receiver = try TLSReceiver(answer: nil)
        do {
            _ = try await upload(to: receiver, fingerprint: TLSReceiver.fingerprint, answerTimeout: 5)
            XCTFail("Expected no answer")
        } catch {
            XCTAssertEqual(error as? DictationClientError, .noAnswer)
        }
    }
}
