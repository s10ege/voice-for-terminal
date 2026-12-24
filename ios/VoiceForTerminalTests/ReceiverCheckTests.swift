import CryptoKit
import XCTest
@testable import VoiceForTerminal

/// A token of a Pairing whose Receiver has not answered yet.
extension PairedToken: @retroactive ExpressibleByStringLiteral {
    public init(stringLiteral value: String) {
        self.init(value: value, wasAnswered: false) {}
    }
}

/// The `/health` reply of a Receiver with this token, for the host name of the request in lower case, as the
/// Receiver reads it, or for `host`.
func healthReply(to request: URLRequest, token: String, host: String? = nil) -> Data {
    let value = request.value(forHTTPHeaderField: "X-Voice-For-Terminal-Challenge") ?? ""
    let message = "voice-for-terminal paired receiver v1\n\(value)\n\(host ?? request.url?.host()?.lowercased() ?? "")"
    let code = HMAC<SHA256>.authenticationCode(for: Data(message.utf8), using: SymmetricKey(data: Data(token.utf8)))
    return Data(#"{"ok":true,"answer":"\#(Data(code).base64EncodedString())"}"#.utf8)
}

/// Answers `/health` as told and takes every Clip.
private final class CheckedTransport: HTTPTransport, @unchecked Sendable {
    typealias Reply = @Sendable (URLRequest) -> (Int, Data)

    private let lock = NSLock()
    private let health: Reply
    private var requests: [URLRequest] = []

    init(health: @escaping Reply) {
        self.health = health
    }

    var recordedRequests: [URLRequest] { lock.withLock { requests } }
    var recordedPaths: [String] { recordedRequests.map { $0.url?.path() ?? "" } }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        lock.withLock { requests.append(request) }
        let (status, data) = request.url?.path() == "/health"
            ? health(request)
            : (200, Data(#"{"text":"merhaba"}"#.utf8))
        return (data, HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!)
    }
}

private final class Memory: @unchecked Sendable {
    @MainActor private(set) var answers = 0

    func token(wasAnswered: Bool) -> PairedToken {
        PairedToken(value: "tok", wasAnswered: wasAnswered) { self.answers += 1 }
    }
}

final class ReceiverCheckTests: XCTestCase {
    private let wifi = ReceiverEndpoints(local: LocalReceiver(
        host: "example-host.local", port: 8766, fingerprint: String(repeating: "ab", count: 32)
    ))
    private let tailscale = ReceiverEndpoints(tailscaleURL: URL(string: "https://Example-Host:8443")!)

    private let withoutARightAnswer: [(String, CheckedTransport.Reply)] = [
        ("no answer", { _ in (200, Data(#"{"ok":true}"#.utf8)) }),
        ("empty answer", { _ in (200, Data(#"{"ok":true,"answer":""}"#.utf8)) }),
        ("another token", { (200, healthReply(to: $0, token: "other")) }),
        ("another host name", { (200, healthReply(to: $0, token: "tok", host: "192.0.2.10")) }),
        ("an earlier value", { request in
            var earlier = request
            earlier.setValue(ReceiverChallenge().value, forHTTPHeaderField: "X-Voice-For-Terminal-Challenge")
            return (200, healthReply(to: earlier, token: "tok"))
        }),
        ("HTTP 404", { _ in (404, Data("not found".utf8)) }),
        ("HTTP 502", { _ in (502, Data()) }),
        ("HTTP 307", { _ in (307, Data()) }),
    ]

    private func client(_ transport: CheckedTransport) -> DictationClient {
        DictationClient(transport: transport, pinnedTransport: { _ in transport })
    }

    /// The same example as in `laptop/tests/test_server.py`.
    func testTheAnswerOfTheReceiverIsAccepted() throws {
        let challenge = ReceiverChallenge(value: Data(0..<32).base64EncodedString())
        let answer = "u0BLmI8jokb2z5qAKIUm1qDgBrquoxZ+01AO5dfVcYQ="
        let url = try XCTUnwrap(URL(string: "https://example-host"))

        XCTAssertTrue(challenge.isAnswered(by: answer, from: url, token: "example-token"))
        XCTAssertFalse(challenge.isAnswered(by: answer, from: url, token: "other-token"))
        XCTAssertFalse(challenge.isAnswered(by: answer, from: url, token: ""))
        XCTAssertFalse(ReceiverChallenge().isAnswered(by: answer, from: url, token: "example-token"))
        let other = try XCTUnwrap(URL(string: "https://192.0.2.10"))
        XCTAssertFalse(challenge.isAnswered(by: answer, from: other, token: "example-token"))
        for wrong in [nil, "", "not Base64", String(answer.dropLast(4))] {
            XCTAssertFalse(challenge.isAnswered(by: wrong, from: url, token: "example-token"))
        }
    }

    func testEveryCheckSendsANewValueAndNeverTheToken() async throws {
        let transport = CheckedTransport { (200, healthReply(to: $0, token: "tok")) }
        for _ in 0..<2 {
            _ = try await client(transport).checkHealth(endpoints: tailscale, token: "tok")
        }

        let requests = transport.recordedRequests
        let values = requests.compactMap { $0.value(forHTTPHeaderField: "X-Voice-For-Terminal-Challenge") }
        XCTAssertEqual(values.compactMap { Data(base64Encoded: $0)?.count }, [32, 32])
        XCTAssertEqual(Set(values).count, 2)
        for request in requests {
            XCTAssertNil(request.value(forHTTPHeaderField: "Authorization"))
            XCTAssertNil(request.httpBody)
            XCTAssertEqual(request.cachePolicy, .reloadIgnoringLocalCacheData)
        }
    }

    func testARightAnswerIsRememberedAndTheClipFollows() async throws {
        for (endpoints, host) in [(wifi, "example-host.local"), (tailscale, "example-host")] {
            for wasAnswered in [false, true] {
                let transport = CheckedTransport { (200, healthReply(to: $0, token: "tok", host: host)) }
                let memory = Memory()

                let text = try await client(transport).uploadAudioData(
                    Data([1]), endpoints: endpoints, token: memory.token(wasAnswered: wasAnswered)
                )

                XCTAssertEqual(text, "merhaba")
                XCTAssertEqual(transport.recordedPaths, ["/health", "/dictate"])
                let answers = await memory.answers
                XCTAssertEqual(answers, 1)
            }
        }
    }

    func testAReceiverThatAnsweredBeforeGetsNothingWithoutARightAnswer() async throws {
        for (name, reply) in withoutARightAnswer {
            for endpoints in [wifi, tailscale] {
                let transport = CheckedTransport(health: reply)
                let memory = Memory()
                let token = memory.token(wasAnswered: true)

                do {
                    _ = try await client(transport).uploadAudioData(Data([1]), endpoints: endpoints, token: token)
                    XCTFail("Sent after \(name)")
                } catch {
                    XCTAssertEqual(error as? DictationClientError, .notPairedReceiver, name)
                }
                do {
                    _ = try await client(transport).checkHealth(endpoints: endpoints, token: token)
                    XCTFail("Connected after \(name)")
                } catch {
                    XCTAssertEqual(error as? DictationClientError, .notPairedReceiver, name)
                }

                XCTAssertEqual(transport.recordedPaths, ["/health", "/health"], name)
                let answers = await memory.answers
                XCTAssertEqual(answers, 0, name)
            }
        }
    }

    func testTheConnectionTestReportsATokenThatDoesNotFitTheReceiver() async throws {
        for endpoints in [wifi, tailscale] {
            let transport = CheckedTransport { (200, healthReply(to: $0, token: "other")) }
            let memory = Memory()
            for token in [memory.token(wasAnswered: false), ""] {
                do {
                    _ = try await client(transport).checkHealth(endpoints: endpoints, token: token)
                    XCTFail("Connected with a token that does not fit")
                } catch {
                    XCTAssertEqual(
                        error.localizedDescription,
                        "The bearer token does not fit this Receiver. Scan its pairing code again, or enter its token."
                    )
                }
            }
            XCTAssertEqual(transport.recordedPaths, ["/health", "/health"])
            let answers = await memory.answers
            XCTAssertEqual(answers, 0)

            // Only the connection test reports it.
            let text = try await client(transport).uploadAudioData(
                Data([1]), endpoints: endpoints, token: memory.token(wasAnswered: false)
            )
            XCTAssertEqual(text, "merhaba")
        }
    }

    func testTheConnectionTestAcceptsAnOlderReceiverWithoutAnAnswer() async throws {
        for (endpoints, path) in [(wifi, ReceiverPath.localNetwork), (tailscale, .tailscale)] {
            let transport = CheckedTransport { _ in (200, Data(#"{"ok":true}"#.utf8)) }
            let connected = try await client(transport).checkHealth(endpoints: endpoints, token: "tok")
            XCTAssertEqual(connected, path)
        }
    }

    func testAnOlderReceiverThatNeverAnsweredStillGetsTheClip() async throws {
        let transport = CheckedTransport { _ in (200, Data(#"{"ok":true}"#.utf8)) }
        let memory = Memory()

        let text = try await client(transport).uploadAudioData(
            Data([1]), endpoints: tailscale, token: memory.token(wasAnswered: false)
        )

        XCTAssertEqual(text, "merhaba")
        let answers = await memory.answers
        XCTAssertEqual(answers, 0)
    }

    func testTheMessageSaysWhatToDo() {
        XCTAssertEqual(
            DictationClientError.notPairedReceiver.localizedDescription,
            "This is not your paired Receiver. Nothing was sent. Start the Receiver on your computer, or pair again."
        )
    }
}
