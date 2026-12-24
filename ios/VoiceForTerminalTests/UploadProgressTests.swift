import Foundation
import XCTest
@testable import VoiceForTerminal

/// A Receiver on this computer that answers `/health` over plain HTTP, takes a Clip and never answers it.
private final class SilentReceiver: @unchecked Sendable {
    enum Behaviour {
        case keepsWaiting
        case closesAfterTheClip
        case closesInTheMiddleOfTheClip
        case redirectsTheHealthCheck
        case redirectsTheClip
    }

    private static let redirect = "HTTP/1.1 307 Temporary Redirect\r\nLocation: /other\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    private static let healthy = "HTTP/1.1 200 OK\r\nContent-Length: 11\r\nConnection: close\r\n\r\n{\"ok\":true}"

    let port: UInt16
    private let listener: Int32
    private let behaviour: Behaviour
    private let lock = NSLock()
    private var tookClip = false
    private var requests: [String] = []

    var hasTheClip: Bool { lock.withLock { tookClip } }
    var recordedRequests: [String] { lock.withLock { requests } }

    init(_ behaviour: Behaviour) throws {
        let listener = socket(AF_INET, SOCK_STREAM, 0)
        var address = sockaddr_in()
        address.sin_family = sa_family_t(AF_INET)
        address.sin_addr.s_addr = inet_addr("127.0.0.1")
        var length = socklen_t(MemoryLayout<sockaddr_in>.size)
        let isListening = withUnsafeMutablePointer(to: &address) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                bind(listener, $0, length) == 0 && listen(listener, 8) == 0 && getsockname(listener, $0, &length) == 0
            }
        }
        self.behaviour = behaviour
        self.listener = listener
        port = UInt16(bigEndian: address.sin_port)
        guard isListening else { throw POSIXError(.EADDRNOTAVAIL) }
        Thread.detachNewThread { [self] in serve() }
    }

    func stop() {
        shutdown(listener, Int32(SHUT_RDWR))
        close(listener)
    }

    private func serve() {
        while true {
            let connection = accept(listener, nil, nil)
            guard connection >= 0 else { return }
            Thread.detachNewThread { [self] in handle(connection) }
        }
    }

    private func handle(_ connection: Int32) {
        var request = Data()
        var buffer = [UInt8](repeating: 0, count: 65_536)
        var expected: Int?
        while expected.map({ request.count < $0 }) ?? true {
            let count = read(connection, &buffer, buffer.count)
            guard count > 0 else { break }
            request.append(contentsOf: buffer[0..<count])
            if behaviour == .closesInTheMiddleOfTheClip, request.count > 1_000_000 { break }
            if expected == nil, let end = request.range(of: Data("\r\n\r\n".utf8)) {
                let headers = String(decoding: request[..<end.lowerBound], as: UTF8.self).lowercased()
                let bodySize = headers.components(separatedBy: "content-length: ").last?
                    .components(separatedBy: "\r\n").first.flatMap(Int.init) ?? 0
                expected = end.upperBound + bodySize
            }
        }
        let line = String(decoding: request.prefix { $0 != 13 }, as: UTF8.self)
        if !line.isEmpty { lock.withLock { requests.append(line) } }
        if line.hasPrefix("GET /health ") {
            send(behaviour == .redirectsTheHealthCheck ? Self.redirect : Self.healthy, on: connection)
            return
        }
        lock.withLock { tookClip = true }
        if behaviour == .redirectsTheClip {
            send(Self.redirect, on: connection)
            return
        }
        // Without an answer: this returns only when the iPhone closes the connection.
        while behaviour == .keepsWaiting, read(connection, &buffer, buffer.count) > 0 {}
        close(connection)
    }

    private func send(_ reply: String, on connection: Int32) {
        _ = reply.withCString { write(connection, $0, strlen($0)) }
        close(connection)
    }
}

/// What the app says when an upload fails, with real connections: only they show how far the Clip got.
final class UploadProgressTests: XCTestCase {
    private static let noAnswer = "No answer in time. The text may already be on your computer. "
        + "Send Again does not paste it twice if your Receiver is up to date."

    private let transports: [(String, HTTPTransport)] = [
        ("Tailscale", URLSessionTransport()),
        ("Same Wi-Fi", PinnedURLSessionTransport(expectedFingerprint: "")),
    ]

    private func failure(
        port: UInt16,
        transport: HTTPTransport,
        bytes: Int = 40_000,
        answerTimeout: TimeInterval = 60
    ) async -> String {
        let client = DictationClient(transport: transport, dictateTimeout: answerTimeout)
        do {
            let text = try await client.uploadAudioData(
                Data(count: bytes),
                endpoints: ReceiverEndpoints(tailscaleURL: URL(string: "http://localhost:\(port)")!),
                token: "tok"
            )
            return "Unexpected answer: \(text)"
        } catch {
            return error.localizedDescription
        }
    }

    func testNoAnswerInTimeAfterTheClipWasSentIsNotReportedAsUnreachable() async throws {
        for (name, transport) in transports {
            let receiver = try SilentReceiver(.keepsWaiting)
            defer { receiver.stop() }
            let message = await failure(port: receiver.port, transport: transport, answerTimeout: 2)
            XCTAssertEqual(message, Self.noAnswer, name)
            XCTAssertTrue(receiver.hasTheClip, name)
        }
    }

    func testAConnectionLostWhileWaitingIsNotReportedAsUnreachable() async throws {
        for (name, transport) in transports {
            let receiver = try SilentReceiver(.closesAfterTheClip)
            defer { receiver.stop() }
            let message = await failure(port: receiver.port, transport: transport)
            XCTAssertEqual(message, Self.noAnswer, name)
        }
    }

    func testAnUploadThatIOSCancelsWhileWaitingIsNotReportedAsUnreachable() async throws {
        for (name, transport) in transports {
            let receiver = try SilentReceiver(.keepsWaiting)
            defer { receiver.stop() }
            let upload = Task { await failure(port: receiver.port, transport: transport) }
            let deadline = Date().addingTimeInterval(30)
            while !receiver.hasTheClip, Date() < deadline {
                try await Task.sleep(nanoseconds: 10_000_000)
            }
            upload.cancel()
            let message = await upload.value
            XCTAssertEqual(message, Self.noAnswer, name)
        }
    }

    func testARedirectIsNotFollowed() async throws {
        let cases: [(SilentReceiver.Behaviour, [String])] = [
            (.redirectsTheHealthCheck, ["GET /health HTTP/1.1"]),
            (.redirectsTheClip, ["GET /health HTTP/1.1", "POST /dictate HTTP/1.1"]),
        ]
        for (name, transport) in transports {
            for (behaviour, requests) in cases {
                let receiver = try SilentReceiver(behaviour)
                defer { receiver.stop() }
                let message = await failure(port: receiver.port, transport: transport)
                XCTAssertEqual(message, "Receiver error (HTTP 307).", name)
                XCTAssertEqual(receiver.recordedRequests, requests, name)
            }
        }
    }

    func testAConnectionLostInTheMiddleOfTheClipSaysThatItDidNotArrive() async throws {
        for (name, transport) in transports {
            let receiver = try SilentReceiver(.closesInTheMiddleOfTheClip)
            defer { receiver.stop() }
            let message = await failure(port: receiver.port, transport: transport, bytes: 24_000_000)
            XCTAssertEqual(
                message,
                "Connection lost while sending. The Clip did not fully reach your Receiver.",
                name
            )
        }
    }

    func testAConnectionLostBeforeIOSReportedAnyProgressCountsAsReachedOnlyForAClip() {
        let lost = URLError(.networkConnectionLost)
        let clip = Data([0])
        XCTAssertEqual(UploadProgress().explain(lost, sending: clip) as? DictationClientError, .uploadInterrupted)
        // A lost health check has to stay a connection failure, so that Tailscale is tried next.
        XCTAssertEqual(UploadProgress().explain(lost, sending: nil) as? URLError, lost)
        let refused = URLError(.cannotConnectToHost)
        XCTAssertEqual(UploadProgress().explain(refused, sending: clip) as? URLError, refused)
    }

    func testCancellationBeforeTheFirstProgressCallbackDoesNotClaimTheReceiverWasUnreachable() {
        let errors: [Error] = [URLError(.cancelled), CancellationError()]
        for error in errors {
            XCTAssertEqual(
                UploadProgress().explain(error, sending: Data([0])) as? DictationClientError,
                .noAnswer
            )
            XCTAssertNil(UploadProgress().explain(error, sending: nil) as? DictationClientError)
        }
    }

    func testAReceiverThatIsNotThereIsReportedAsUnreachable() async throws {
        for (name, transport) in transports {
            let receiver = try SilentReceiver(.keepsWaiting)
            receiver.stop()
            let message = await failure(port: receiver.port, transport: transport)
            XCTAssertTrue(message.hasPrefix("Cannot reach Receiver: "), "\(name): \(message)")
        }
    }
}
