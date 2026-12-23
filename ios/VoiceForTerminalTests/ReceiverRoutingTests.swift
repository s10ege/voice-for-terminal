import XCTest
@testable import VoiceForTerminal

private final class RoutingTransport: HTTPTransport, @unchecked Sendable {
    typealias Handler = (URLRequest) throws -> (Data, URLResponse)

    private let lock = NSLock()
    private let handler: Handler
    private var requests: [URLRequest] = []

    init(handler: @escaping Handler) {
        self.handler = handler
    }

    var recordedRequests: [URLRequest] {
        lock.withLock { requests }
    }

    var recordedPaths: [String] {
        recordedRequests.map { $0.url?.path ?? "" }
    }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        lock.withLock { requests.append(request) }
        return try handler(request)
    }

    /// A receiver that answers `/health` and `/dictate` successfully.
    static func healthy(transcript: String = "merhaba") -> RoutingTransport {
        RoutingTransport { request in
            if request.url?.path == "/health" {
                return (Data(#"{"ok":true}"#.utf8), response(for: request, statusCode: 200))
            }
            return (Data(#"{"text":"\#(transcript)"}"#.utf8), response(for: request, statusCode: 200))
        }
    }

    /// A receiver that cannot be reached: wrong Wi-Fi, blocked, or asleep.
    static func unreachable() -> RoutingTransport {
        RoutingTransport { _ in throw URLError(.cannotConnectToHost) }
    }

    /// A different device answering with a certificate that is not the paired one.
    static func wrongCertificate() -> RoutingTransport {
        RoutingTransport { _ in throw CertificatePinningError.mismatch }
    }

    /// A laptop that answers but rejects the bearer token.
    static func rejectingToken() -> RoutingTransport {
        RoutingTransport { request in
            if request.url?.path == "/health" {
                return (Data(#"{"ok":true}"#.utf8), response(for: request, statusCode: 200))
            }
            return (Data(#"{"error":"unauthorized"}"#.utf8), response(for: request, statusCode: 401))
        }
    }

    /// A laptop that answers `/health` but whose `/dictate` reply never arrives: a slow
    /// transcription, or Wi-Fi dropping after the recording was sent.
    static func timingOutAfterUpload() -> RoutingTransport {
        RoutingTransport { request in
            if request.url?.path == "/health" {
                return (Data(#"{"ok":true}"#.utf8), response(for: request, statusCode: 200))
            }
            throw DictationClientError.noAnswer
        }
    }

    private static func response(for request: URLRequest, statusCode: Int) -> URLResponse {
        HTTPURLResponse(url: request.url!, statusCode: statusCode, httpVersion: "HTTP/1.1", headerFields: nil)!
    }
}

private final class PinnedReceivers: @unchecked Sendable {
    private let lock = NSLock()
    private var receivers: [LocalReceiver] = []

    func record(_ receiver: LocalReceiver) {
        lock.withLock { receivers.append(receiver) }
    }

    var all: [LocalReceiver] {
        lock.withLock { receivers }
    }
}

final class ReceiverRoutingTests: XCTestCase {
    private let local = LocalReceiver(
        host: "vft-1a2b3c4d.local",
        port: 8766,
        fingerprint: String(repeating: "ab", count: 32)
    )!
    private let tailscaleURL = URL(string: "https://laptop.example.ts.net")!
    private let audio = Data("fake-m4a".utf8)

    private func makeClient(
        local localTransport: RoutingTransport,
        tailscale tailscaleTransport: RoutingTransport,
        pinned: PinnedReceivers = PinnedReceivers()
    ) -> DictationClient {
        DictationClient(
            transport: tailscaleTransport,
            pinnedTransport: { receiver in
                pinned.record(receiver)
                return localTransport
            }
        )
    }

    private func upload(
        _ client: DictationClient,
        to endpoints: ReceiverEndpoints
    ) async throws -> String {
        try await client.uploadAudioData(audio, endpoints: endpoints, token: "tok")
    }

    func testSameWiFiIsUsedFirstAndTailscaleIsLeftAlone() async throws {
        let wifi = RoutingTransport.healthy(transcript: "from wifi")
        let tailscale = RoutingTransport.healthy(transcript: "from tailscale")
        let client = makeClient(local: wifi, tailscale: tailscale)

        let text = try await upload(client, to: ReceiverEndpoints(local: local, tailscaleURL: tailscaleURL))

        XCTAssertEqual(text, "from wifi")
        XCTAssertEqual(wifi.recordedPaths, ["/health", "/dictate"])
        XCTAssertEqual(wifi.recordedRequests.first?.url?.absoluteString, "https://vft-1a2b3c4d.local:8766/health")
        XCTAssertTrue(tailscale.recordedRequests.isEmpty)
    }

    func testLocalTransportIsPinnedToThePairedFingerprint() async throws {
        let pinned = PinnedReceivers()
        let client = makeClient(local: .healthy(), tailscale: .healthy(), pinned: pinned)

        _ = try await upload(client, to: ReceiverEndpoints(local: local))

        XCTAssertEqual(pinned.all, [local])
        XCTAssertEqual(pinned.all.first?.fingerprint, String(repeating: "ab", count: 32))
    }

    func testTailscaleIsUsedWhenTheLocalReceiverCannotBeReached() async throws {
        let wifi = RoutingTransport.unreachable()
        let tailscale = RoutingTransport.healthy(transcript: "from tailscale")
        let client = makeClient(local: wifi, tailscale: tailscale)

        let text = try await upload(client, to: ReceiverEndpoints(local: local, tailscaleURL: tailscaleURL))

        XCTAssertEqual(text, "from tailscale")
        XCTAssertEqual(wifi.recordedPaths, ["/health"])
        XCTAssertEqual(tailscale.recordedPaths, ["/health", "/dictate"])
    }

    func testTailscaleIsUsedWhenTheLocalCertificateDoesNotMatch() async throws {
        let wifi = RoutingTransport.wrongCertificate()
        let tailscale = RoutingTransport.healthy(transcript: "from tailscale")
        let client = makeClient(local: wifi, tailscale: tailscale)

        let text = try await upload(client, to: ReceiverEndpoints(local: local, tailscaleURL: tailscaleURL))

        XCTAssertEqual(text, "from tailscale")
        XCTAssertEqual(wifi.recordedPaths, ["/health"])
    }

    func testAnswerFromTheLocalReceiverIsNeverRetriedOverTailscale() async throws {
        let wifi = RoutingTransport.rejectingToken()
        let tailscale = RoutingTransport.healthy()
        let client = makeClient(local: wifi, tailscale: tailscale)

        do {
            _ = try await upload(client, to: ReceiverEndpoints(local: local, tailscaleURL: tailscaleURL))
            XCTFail("Expected unauthorized")
        } catch let error as DictationClientError {
            XCTAssertEqual(error, .unauthorized)
        }
        XCTAssertTrue(tailscale.recordedRequests.isEmpty)
    }

    func testUploadSentToTheLocalReceiverIsNeverResentOverTailscale() async throws {
        let wifi = RoutingTransport.timingOutAfterUpload()
        let tailscale = RoutingTransport.healthy()
        let client = makeClient(local: wifi, tailscale: tailscale)

        do {
            _ = try await upload(client, to: ReceiverEndpoints(local: local, tailscaleURL: tailscaleURL))
            XCTFail("Expected no answer")
        } catch let error as DictationClientError {
            XCTAssertEqual(error, .noAnswer)
        }
        XCTAssertEqual(wifi.recordedPaths, ["/health", "/dictate"])
        XCTAssertFalse(tailscale.recordedPaths.contains("/dictate"))
    }

    func testUnreachableWiFiWithoutTailscaleNamesTheLikelyCauses() async throws {
        let wifi = RoutingTransport.unreachable()
        let client = makeClient(local: wifi, tailscale: .healthy())

        do {
            _ = try await upload(client, to: ReceiverEndpoints(local: local))
            XCTFail("Expected an unreachable error")
        } catch let error as DictationClientError {
            XCTAssertEqual(error, .localNetworkUnreachable(tailscalePaired: false))
            let message = error.localizedDescription
            XCTAssertTrue(message.contains("same Wi-Fi"), message)
            XCTAssertTrue(message.contains("reach each other"), message)
            XCTAssertTrue(message.contains("awake"), message)
            XCTAssertFalse(message.contains("Tailscale"), message)
        }
        XCTAssertEqual(wifi.recordedPaths, ["/health"], "Nothing is uploaded to a receiver that did not answer")
    }

    func testUploadThatReachedTheWiFiOnlyReceiverIsNotReportedAsUnreachable() async throws {
        let wifi = RoutingTransport.timingOutAfterUpload()
        let client = makeClient(local: wifi, tailscale: .healthy())

        do {
            _ = try await upload(client, to: ReceiverEndpoints(local: local))
            XCTFail("Expected no answer")
        } catch let error as DictationClientError {
            XCTAssertEqual(error, .noAnswer)
        }
        XCTAssertEqual(wifi.recordedPaths, ["/health", "/dictate"])
    }

    func testUploadThatReachedTheTailscaleReceiverIsNotReportedAsUnreachable() async throws {
        let tailscale = RoutingTransport.timingOutAfterUpload()
        let client = makeClient(local: .unreachable(), tailscale: tailscale)

        do {
            _ = try await upload(client, to: ReceiverEndpoints(local: local, tailscaleURL: tailscaleURL))
            XCTFail("Expected no answer")
        } catch let error as DictationClientError {
            XCTAssertEqual(error, .noAnswer)
        }
        XCTAssertEqual(tailscale.recordedPaths, ["/health", "/dictate"])
    }

    func testTailscaleOnlyUploadWithoutAnAnswerIsSentOnceAndNotReportedAsUnreachable() async throws {
        let tailscale = RoutingTransport.timingOutAfterUpload()
        let client = makeClient(local: .healthy(), tailscale: tailscale)

        do {
            _ = try await upload(client, to: ReceiverEndpoints(tailscaleURL: tailscaleURL))
            XCTFail("Expected no answer")
        } catch let error as DictationClientError {
            XCTAssertEqual(error, .noAnswer)
        }
        XCTAssertEqual(tailscale.recordedPaths, ["/health", "/dictate"])
    }

    func testWhenNeitherWiFiNorTailscaleWorksTheErrorSaysSo() async throws {
        let client = makeClient(local: .unreachable(), tailscale: .unreachable())

        do {
            _ = try await upload(client, to: ReceiverEndpoints(local: local, tailscaleURL: tailscaleURL))
            XCTFail("Expected an unreachable error")
        } catch let error as DictationClientError {
            XCTAssertEqual(error, .localNetworkUnreachable(tailscalePaired: true))
            XCTAssertTrue(error.localizedDescription.contains("Tailscale"))
            XCTAssertTrue(error.localizedDescription.contains("same Wi-Fi"))
        }
    }

    func testMismatchedCertificateWithoutTailscaleIsReportedAsNotTheLaptopYouPaired() async throws {
        let client = makeClient(local: .wrongCertificate(), tailscale: .healthy())

        do {
            _ = try await upload(client, to: ReceiverEndpoints(local: local))
            XCTFail("Expected a certificate mismatch")
        } catch let error as DictationClientError {
            XCTAssertEqual(error, .certificateMismatch)
            XCTAssertTrue(error.localizedDescription.contains("Scan a new pairing code"))
        }
    }

    func testPlainTailscaleOnlyPairingKeepsTheOriginalNetworkError() async throws {
        let client = makeClient(local: .healthy(), tailscale: .unreachable())

        do {
            _ = try await upload(client, to: ReceiverEndpoints(tailscaleURL: tailscaleURL))
            XCTFail("Expected a network error")
        } catch let error as DictationClientError {
            guard case .networkError = error else {
                return XCTFail("Expected networkError, got \(error)")
            }
        }
    }

    func testHealthCheckReportsWhichPathWorked() async throws {
        let wifiClient = makeClient(local: .healthy(), tailscale: .healthy())
        let both = ReceiverEndpoints(local: local, tailscaleURL: tailscaleURL)
        let wifiPath = try await wifiClient.checkHealth(endpoints: both, token: "tok")
        XCTAssertEqual(wifiPath, .localNetwork)

        let fallbackClient = makeClient(local: .unreachable(), tailscale: .healthy())
        let fallbackPath = try await fallbackClient.checkHealth(endpoints: both, token: "tok")
        XCTAssertEqual(fallbackPath, .tailscale)
    }

    func testLocalHealthRequestUsesHTTPSAndAShortTimeoutOnlyWhenThereIsAFallback() async throws {
        let wifi = RoutingTransport.healthy()
        let client = makeClient(local: wifi, tailscale: .healthy())

        _ = try await client.checkHealth(endpoints: ReceiverEndpoints(local: local, tailscaleURL: tailscaleURL), token: "tok")
        _ = try await client.checkHealth(endpoints: ReceiverEndpoints(local: local), token: "tok")

        let requests = wifi.recordedRequests
        XCTAssertEqual(requests.map { $0.url?.scheme }, ["https", "https"])
        XCTAssertEqual(requests[0].timeoutInterval, DictationClient.localProbeTimeout)
        XCTAssertEqual(requests[1].timeoutInterval, 10)
    }

    func testNoEndpointsIsAnInvalidConfiguration() async throws {
        let client = makeClient(local: .healthy(), tailscale: .healthy())
        do {
            _ = try await upload(client, to: ReceiverEndpoints())
            XCTFail("Expected invalidBaseURL")
        } catch let error as DictationClientError {
            XCTAssertEqual(error, .invalidBaseURL)
        }
    }
}
