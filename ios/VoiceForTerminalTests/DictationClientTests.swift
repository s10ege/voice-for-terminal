import XCTest
@testable import VoiceForTerminal

private final class MockHTTPTransport: HTTPTransport, @unchecked Sendable {
    typealias Handler = (URLRequest) throws -> (Data, URLResponse)

    private let lock = NSLock()
    private var handlers: [Handler]
    private let handlesHealth: Bool
    private(set) var recordedRequests: [URLRequest] = []

    /// Answers `/health` like an older Receiver and does not record it, unless a handler does that.
    init(handlers: [Handler], handlesHealth: Bool = false) {
        self.handlers = handlers
        self.handlesHealth = handlesHealth
    }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        if !handlesHealth, let url = request.url, url.path() == "/health" {
            let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!
            return (Data(#"{"ok":true}"#.utf8), response)
        }
        let handler: Handler = lock.withLock {
            recordedRequests.append(request)
            precondition(!handlers.isEmpty, "Unexpected HTTP request #\(recordedRequests.count)")
            return handlers.removeFirst()
        }
        return try handler(request)
    }
}

final class DictationClientTests: XCTestCase {
    private let baseURL = URL(string: "https://laptop.tailnet.ts.net")!
    private var endpoints: ReceiverEndpoints { ReceiverEndpoints(tailscaleURL: baseURL) }

    func testMakeHealthRequestBuildsUnauthenticatedGET() {
        let request = DictationClient.makeHealthRequest(baseURL: baseURL, challenge: ReceiverChallenge())

        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertEqual(request.url?.absoluteString, "https://laptop.tailnet.ts.net/health")
        XCTAssertNil(request.value(forHTTPHeaderField: "Authorization"))
    }

    func testMakeDictateRequestSetsAuthorizationContentTypeAndBody() throws {
        let payload = Data([0x00, 0x01, 0x02, 0x03])
        let request = try DictationClient.makeDictateRequest(
            baseURL: baseURL,
            token: "  secret-token-123 \n",
            audioData: payload
        )

        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.absoluteString, "https://laptop.tailnet.ts.net/dictate")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer secret-token-123")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Content-Type"), "audio/mp4")
        XCTAssertNil(request.value(forHTTPHeaderField: DictationClient.languageHeaderField))
        XCTAssertEqual(request.httpBody, payload)
    }

    func testMakeDictateRequestSetsLanguageHeaderForTurkishAndEnglishAndOmitsForAuto() throws {
        let payload = Data([0x00, 0x01, 0x02, 0x03])

        let autoRequest = try DictationClient.makeDictateRequest(
            baseURL: baseURL,
            token: "tok",
            audioData: payload,
            language: .auto
        )
        XCTAssertNil(autoRequest.value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"))

        let turkishRequest = try DictationClient.makeDictateRequest(
            baseURL: baseURL,
            token: "tok",
            audioData: payload,
            language: .turkish
        )
        XCTAssertEqual(turkishRequest.value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"), "tr")

        let englishRequest = try DictationClient.makeDictateRequest(
            baseURL: baseURL,
            token: "tok",
            audioData: payload,
            language: .english
        )
        XCTAssertEqual(englishRequest.value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"), "en")
    }

    func testMakeDictateRequestValidatesTokenAndBodySize() {
        let sample = Data([0xAA, 0xBB])

        XCTAssertThrowsError(
            try DictationClient.makeDictateRequest(baseURL: baseURL, token: "   ", audioData: sample)
        ) { error in
            XCTAssertEqual(error as? DictationClientError, .missingToken)
        }

        XCTAssertThrowsError(
            try DictationClient.makeDictateRequest(baseURL: baseURL, token: "tok", audioData: Data())
        ) { error in
            XCTAssertEqual(error as? DictationClientError, .emptyRecording)
        }

        let oversized = Data(count: DictationClient.maxBodyBytes + 1)
        XCTAssertThrowsError(
            try DictationClient.makeDictateRequest(baseURL: baseURL, token: "tok", audioData: oversized)
        ) { error in
            XCTAssertEqual(
                error as? DictationClientError,
                .recordingTooLarge(byteCount: DictationClient.maxBodyBytes + 1)
            )
        }
    }

    func testMapDictateResponseMapsContractStatusCodes() throws {
        let okData = Data(#"{"text":"merhaba Claude Code"}"#.utf8)
        let okResponse = makeHTTPResponse(path: "dictate", statusCode: 200)
        XCTAssertEqual(try DictationClient.mapDictateResponse(data: okData, response: okResponse), "merhaba Claude Code")

        XCTAssertThrowsError(
            try DictationClient.mapDictateResponse(data: Data("not-json".utf8), response: okResponse)
        ) { error in
            XCTAssertEqual(error as? DictationClientError, .invalidResponse)
        }

        XCTAssertThrowsError(
            try DictationClient.mapDictateResponse(data: Data(), response: makeHTTPResponse(path: "dictate", statusCode: 401))
        ) { error in
            XCTAssertEqual(error as? DictationClientError, .unauthorized)
        }

        XCTAssertThrowsError(
            try DictationClient.mapDictateResponse(data: Data(), response: makeHTTPResponse(path: "dictate", statusCode: 400))
        ) { error in
            XCTAssertEqual(error as? DictationClientError, .badRequest)
        }

        XCTAssertThrowsError(
            try DictationClient.mapDictateResponse(data: Data(), response: makeHTTPResponse(path: "dictate", statusCode: 503))
        ) { error in
            XCTAssertEqual(error as? DictationClientError, .transcriptionFailed)
        }

        XCTAssertThrowsError(
            try DictationClient.mapDictateResponse(data: Data(), response: makeHTTPResponse(path: "dictate", statusCode: 502))
        ) { error in
            XCTAssertEqual(error as? DictationClientError, .serverError(statusCode: 502))
        }
    }

    func testCheckHealthValidatesOkTrue() async throws {
        let okTransport = MockHTTPTransport(handlers: [
            { _ in (Data(#"{"ok":true}"#.utf8), self.makeHTTPResponse(path: "health", statusCode: 200)) }
        ], handlesHealth: true)
        let okClient = DictationClient(transport: okTransport)
        let path = try await okClient.checkHealth(endpoints: endpoints, token: "tok")
        XCTAssertEqual(path, .tailscale)
        XCTAssertEqual(okTransport.recordedRequests.count, 1)

        let badBodyTransport = MockHTTPTransport(handlers: [
            { _ in (Data(#"{"ok":false}"#.utf8), self.makeHTTPResponse(path: "health", statusCode: 200)) }
        ], handlesHealth: true)
        let badBodyClient = DictationClient(transport: badBodyTransport)
        do {
            _ = try await badBodyClient.checkHealth(endpoints: endpoints, token: "tok")
            XCTFail("Expected invalidResponse error")
        } catch let error as DictationClientError {
            XCTAssertEqual(error, .invalidResponse)
        }
    }

    func testUploadRecordingSucceedsAndDeletesFile() async throws {
        let fileURL = try makeTempAudioFile()
        defer { try? FileManager.default.removeItem(at: fileURL) }

        let transport = MockHTTPTransport(handlers: [
            { _ in (Data(#"{"text":"merhaba"}"#.utf8), self.makeHTTPResponse(path: "dictate", statusCode: 200)) },
        ])
        let client = DictationClient(transport: transport)

        let text = try await client.uploadRecording(at: fileURL, endpoints: endpoints, token: "tok")

        XCTAssertEqual(text, "merhaba")
        XCTAssertEqual(transport.recordedRequests.count, 1)
        XCTAssertNil(transport.recordedRequests[0].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"))
        XCTAssertFalse(FileManager.default.fileExists(atPath: fileURL.path))
    }

    func testUploadRecordingForwardsLanguageHeaderForTurkishEnglishAndAuto() async throws {
        let cases: [(DictationLanguage, String?)] = [
            (.turkish, "tr"),
            (.english, "en"),
            (.auto, nil),
        ]

        for (language, expectedHeader) in cases {
            let fileURL = try makeTempAudioFile()
            defer { try? FileManager.default.removeItem(at: fileURL) }

            let transport = MockHTTPTransport(handlers: [
                { _ in (Data(#"{"text":"ok"}"#.utf8), self.makeHTTPResponse(path: "dictate", statusCode: 200)) },
            ])
            let client = DictationClient(transport: transport)

            let text = try await client.uploadRecording(
                at: fileURL,
                endpoints: endpoints,
                token: "tok",
                language: language
            )

            XCTAssertEqual(text, "ok")
            XCTAssertEqual(transport.recordedRequests.count, 1)
            XCTAssertEqual(
                transport.recordedRequests[0].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
                expectedHeader
            )
            XCTAssertFalse(FileManager.default.fileExists(atPath: fileURL.path))
        }
    }

    func testUploadRecordingSendsTheFileNameAsTheClipID() async throws {
        let fileURL = try makeTempAudioFile()
        defer { try? FileManager.default.removeItem(at: fileURL) }
        let transport = MockHTTPTransport(handlers: [
            { _ in (Data(), self.makeHTTPResponse(path: "dictate", statusCode: 503)) },
            { _ in (Data(#"{"text":"ok"}"#.utf8), self.makeHTTPResponse(path: "dictate", statusCode: 200)) },
        ])
        let client = DictationClient(transport: transport)

        _ = try? await client.uploadRecording(at: fileURL, endpoints: endpoints, token: "tok")
        _ = try await client.uploadRecording(at: fileURL, endpoints: endpoints, token: "tok")

        XCTAssertEqual(
            transport.recordedRequests.map { $0.value(forHTTPHeaderField: "X-Voice-For-Terminal-Clip") },
            [fileURL.lastPathComponent, fileURL.lastPathComponent]
        )
    }

    func testUploadRecordingKeepsTheFileWhenNothingWasPasted() async throws {
        let answers = [
            (#"{"text":"merhaba","pasted":false}"#, "Not pasted: merhaba"),
            (#"{"text":"","pasted":false}"#, "No words recognised, nothing pasted."),
            (#"{"text":" \n"}"#, "No words recognised, nothing pasted."),
        ]
        for (answer, expected) in answers {
            let fileURL = try makeTempAudioFile()
            defer { try? FileManager.default.removeItem(at: fileURL) }
            let client = DictationClient(transport: MockHTTPTransport(handlers: [
                { _ in (Data(answer.utf8), self.makeHTTPResponse(path: "dictate", statusCode: 200)) },
            ]))

            do {
                let text = try await client.uploadRecording(at: fileURL, endpoints: endpoints, token: "tok")
                XCTFail("Reported as sent: \(text)")
            } catch {
                XCTAssertEqual(error.localizedDescription, expected)
            }
            XCTAssertTrue(FileManager.default.fileExists(atPath: fileURL.path))
        }
    }

    func testAnswerWithAPasteAndAnswerOfAnOlderReceiverCountAsSent() async throws {
        for answer in [#"{"text":"merhaba","pasted":true}"#, #"{"text":"merhaba"}"#] {
            let fileURL = try makeTempAudioFile()
            defer { try? FileManager.default.removeItem(at: fileURL) }
            let client = DictationClient(transport: MockHTTPTransport(handlers: [
                { _ in (Data(answer.utf8), self.makeHTTPResponse(path: "dictate", statusCode: 200)) },
            ]))

            let text = try await client.uploadRecording(at: fileURL, endpoints: endpoints, token: "tok")

            XCTAssertEqual(text, "merhaba")
            XCTAssertFalse(FileManager.default.fileExists(atPath: fileURL.path))
        }
    }

    func testUploadRecordingDoesNotResendAfterTimeoutOr503AndKeepsFile() async throws {
        let failures: [MockHTTPTransport.Handler] = [
            { _ in throw URLError(.timedOut) },
            { _ in (Data(), self.makeHTTPResponse(path: "dictate", statusCode: 503)) },
        ]

        for failure in failures {
            let fileURL = try makeTempAudioFile()
            defer { try? FileManager.default.removeItem(at: fileURL) }

            // A second request would re-send audio the laptop may already have pasted.
            let transport = MockHTTPTransport(handlers: [
                failure,
                { _ in (Data(#"{"text":"pasted twice"}"#.utf8), self.makeHTTPResponse(path: "dictate", statusCode: 200)) },
            ])
            let client = DictationClient(transport: transport)

            do {
                _ = try await client.uploadRecording(at: fileURL, endpoints: endpoints, token: "tok")
                XCTFail("Expected the first failure to surface")
            } catch is DictationClientError {
                // expected
            }

            XCTAssertEqual(transport.recordedRequests.count, 1)
            XCTAssertTrue(FileManager.default.fileExists(atPath: fileURL.path))
        }
    }

    func testUploadRecordingDoesNotRetryOn401AndKeepsFile() async throws {
        let fileURL = try makeTempAudioFile()
        defer { try? FileManager.default.removeItem(at: fileURL) }

        let transport = MockHTTPTransport(handlers: [
            { _ in (Data(), self.makeHTTPResponse(path: "dictate", statusCode: 401)) },
        ])
        let client = DictationClient(transport: transport)

        do {
            _ = try await client.uploadRecording(at: fileURL, endpoints: endpoints, token: "wrong")
            XCTFail("Expected unauthorized")
        } catch let error as DictationClientError {
            XCTAssertEqual(error, .unauthorized)
        }

        XCTAssertEqual(transport.recordedRequests.count, 1)
        XCTAssertTrue(FileManager.default.fileExists(atPath: fileURL.path))
    }

    func testDictateTimeoutScalesWithAudioDurationAndCapsAtTenMinutes() {
        XCTAssertEqual(DictationClient.dictateTimeout(forAudioDuration: nil), 30, accuracy: 0.001)
        XCTAssertEqual(DictationClient.dictateTimeout(forAudioDuration: 0), 30, accuracy: 0.001)
        XCTAssertEqual(DictationClient.dictateTimeout(forAudioDuration: -5), 30, accuracy: 0.001)
        XCTAssertEqual(DictationClient.dictateTimeout(forAudioDuration: .nan), 30, accuracy: 0.001)
        XCTAssertEqual(DictationClient.dictateTimeout(forAudioDuration: 5), 40, accuracy: 0.001)
        XCTAssertEqual(DictationClient.dictateTimeout(forAudioDuration: 60), 150, accuracy: 0.001)
        XCTAssertEqual(DictationClient.dictateTimeout(forAudioDuration: 300), 600, accuracy: 0.001)
        XCTAssertEqual(DictationClient.dictateTimeout(forAudioDuration: 900), 600, accuracy: 0.001)
    }

    func testUploadRecordingScalesTimeoutForFiveMinuteClipAndRetryFileSize() async throws {
        let fileURL = try makeTempAudioFile()
        defer { try? FileManager.default.removeItem(at: fileURL) }

        let transport = MockHTTPTransport(handlers: [
            { _ in (Data(#"{"text":"long clip"}"#.utf8), self.makeHTTPResponse(path: "dictate", statusCode: 200)) },
        ])
        let client = DictationClient(transport: transport)

        let text = try await client.uploadRecording(
            at: fileURL,
            endpoints: endpoints,
            token: "tok",
            audioDuration: 300
        )

        XCTAssertEqual(text, "long clip")
        XCTAssertEqual(transport.recordedRequests.count, 1)
        XCTAssertEqual(transport.recordedRequests[0].timeoutInterval, 600, accuracy: 0.001)

        // When audioDuration is nil (e.g. retrying a saved clip whose metadata cannot be read),
        // file size still expands the timeout beyond the 30s base.
        let largeRetryURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("voice-for-terminal-retry-\(UUID().uuidString).m4a")
        try Data(count: 1_200_000).write(to: largeRetryURL)
        defer { try? FileManager.default.removeItem(at: largeRetryURL) }

        let retryTransport = MockHTTPTransport(handlers: [
            { _ in (Data(#"{"text":"retried"}"#.utf8), self.makeHTTPResponse(path: "dictate", statusCode: 200)) },
        ])
        let retryClient = DictationClient(transport: retryTransport)

        _ = try await retryClient.uploadRecording(at: largeRetryURL, endpoints: endpoints, token: "tok")
        XCTAssertEqual(retryTransport.recordedRequests[0].timeoutInterval, 600, accuracy: 0.001)
    }

    private func makeHTTPResponse(path: String, statusCode: Int) -> HTTPURLResponse {
        HTTPURLResponse(
            url: baseURL.appendingPathComponent(path),
            statusCode: statusCode,
            httpVersion: "HTTP/1.1",
            headerFields: nil
        )!
    }

    private func makeTempAudioFile() throws -> URL {
        let url = FileManager.default.temporaryDirectory
            .appendingPathComponent("voice-for-terminal-test-\(UUID().uuidString).m4a")
        try Data([0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70]).write(to: url)
        return url
    }
}
