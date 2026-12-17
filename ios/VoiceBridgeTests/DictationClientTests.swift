import XCTest
@testable import VoiceBridge

private final class MockHTTPTransport: HTTPTransport, @unchecked Sendable {
    typealias Handler = (URLRequest) throws -> (Data, URLResponse)

    private let lock = NSLock()
    private var handlers: [Handler]
    private(set) var recordedRequests: [URLRequest] = []

    init(handlers: [Handler]) {
        self.handlers = handlers
    }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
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

    func testMakeHealthRequestBuildsUnauthenticatedGET() {
        let request = DictationClient.makeHealthRequest(baseURL: baseURL)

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
        XCTAssertNil(autoRequest.value(forHTTPHeaderField: "X-VoiceBridge-Language"))

        let turkishRequest = try DictationClient.makeDictateRequest(
            baseURL: baseURL,
            token: "tok",
            audioData: payload,
            language: .turkish
        )
        XCTAssertEqual(turkishRequest.value(forHTTPHeaderField: "X-VoiceBridge-Language"), "tr")

        let englishRequest = try DictationClient.makeDictateRequest(
            baseURL: baseURL,
            token: "tok",
            audioData: payload,
            language: .english
        )
        XCTAssertEqual(englishRequest.value(forHTTPHeaderField: "X-VoiceBridge-Language"), "en")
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
        ])
        let okClient = DictationClient(transport: okTransport)
        try await okClient.checkHealth(baseURL: baseURL)
        XCTAssertEqual(okTransport.recordedRequests.count, 1)

        let badBodyTransport = MockHTTPTransport(handlers: [
            { _ in (Data(#"{"ok":false}"#.utf8), self.makeHTTPResponse(path: "health", statusCode: 200)) }
        ])
        let badBodyClient = DictationClient(transport: badBodyTransport)
        do {
            try await badBodyClient.checkHealth(baseURL: baseURL)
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

        let text = try await client.uploadRecording(at: fileURL, baseURL: baseURL, token: "tok")

        XCTAssertEqual(text, "merhaba")
        XCTAssertEqual(transport.recordedRequests.count, 1)
        XCTAssertNil(transport.recordedRequests[0].value(forHTTPHeaderField: "X-VoiceBridge-Language"))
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
                baseURL: baseURL,
                token: "tok",
                language: language
            )

            XCTAssertEqual(text, "ok")
            XCTAssertEqual(transport.recordedRequests.count, 1)
            XCTAssertEqual(
                transport.recordedRequests[0].value(forHTTPHeaderField: "X-VoiceBridge-Language"),
                expectedHeader
            )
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
                _ = try await client.uploadRecording(at: fileURL, baseURL: baseURL, token: "tok")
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
            _ = try await client.uploadRecording(at: fileURL, baseURL: baseURL, token: "wrong")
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
            baseURL: baseURL,
            token: "tok",
            audioDuration: 300
        )

        XCTAssertEqual(text, "long clip")
        XCTAssertEqual(transport.recordedRequests.count, 1)
        XCTAssertEqual(transport.recordedRequests[0].timeoutInterval, 600, accuracy: 0.001)

        // When audioDuration is nil (e.g. retrying a saved clip whose metadata cannot be read),
        // file size still expands the timeout beyond the 30s base.
        let largeRetryURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("voicebridge-retry-\(UUID().uuidString).m4a")
        try Data(count: 1_200_000).write(to: largeRetryURL)
        defer { try? FileManager.default.removeItem(at: largeRetryURL) }

        let retryTransport = MockHTTPTransport(handlers: [
            { _ in (Data(#"{"text":"retried"}"#.utf8), self.makeHTTPResponse(path: "dictate", statusCode: 200)) },
        ])
        let retryClient = DictationClient(transport: retryTransport)

        _ = try await retryClient.uploadRecording(at: largeRetryURL, baseURL: baseURL, token: "tok")
        XCTAssertEqual(retryTransport.recordedRequests[0].timeoutInterval, 600, accuracy: 0.001)
    }

    func testMakeDictateUploadRequestLeavesHTTPBodyNilForBackgroundUploads() throws {
        let request = try DictationClient.makeDictateUploadRequest(
            baseURL: baseURL,
            token: "tok",
            fileSize: 1_500_000,
            timeoutInterval: 600
        )
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer tok")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Content-Type"), "audio/mp4")
        XCTAssertEqual(request.timeoutInterval, 600, accuracy: 0.001)
        XCTAssertNil(request.httpBody)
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
            .appendingPathComponent("voicebridge-test-\(UUID().uuidString).m4a")
        try Data([0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70]).write(to: url)
        return url
    }
}
