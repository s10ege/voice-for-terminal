import XCTest
@testable import VoiceBridge

private final class CoordinatorInMemoryTokenStore: TokenStoring, @unchecked Sendable {
    private let lock = NSLock()
    private var storedToken: String?

    init(token: String? = nil) {
        self.storedToken = token
    }

    func loadToken() -> String? {
        lock.withLock { storedToken }
    }

    func saveToken(_ token: String) throws {
        lock.withLock {
            storedToken = token
        }
    }
}

private final class CoordinatorMockHTTPTransport: HTTPTransport, @unchecked Sendable {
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

@MainActor
private final class CoordinatorMockRecorder: AudioRecording {
    var requiresMicrophonePermission: Bool { false }

    var nextFileURL: URL
    private var activeFileURL: URL?

    init(fileURL: URL) {
        self.nextFileURL = fileURL
    }

    func startRecording(
        onAutoStop: @escaping @MainActor (SilenceDetector.StopReason) -> Void
    ) throws -> URL {
        try Data([0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70]).write(to: nextFileURL)
        activeFileURL = nextFileURL
        return nextFileURL
    }

    func stopRecording() -> URL? {
        let url = activeFileURL
        activeFileURL = nil
        return url
    }

    func cancelRecording() {
        if let url = activeFileURL {
            try? FileManager.default.removeItem(at: url)
        }
        activeFileURL = nil
    }
}

@MainActor
private final class MockLiveActivityManager: LiveActivityManaging {
    var areActivitiesEnabled: Bool = true

    func startListening(startedAt: Date) async throws {}
    func updateUploading(startedAt: Date) async {}
    func finishSent(startedAt: Date, preview: String) async {}
    func finishFailed(startedAt: Date, message: String) async {}
    func endImmediately() async {}
}

final class DictationCoordinatorTests: XCTestCase {
    private let baseURL = URL(string: "https://laptop.tailnet.ts.net")!
    private var suiteName: String!
    private var defaults: UserDefaults!
    private var tempDir: URL!

    override func setUpWithError() throws {
        try super.setUpWithError()
        suiteName = "VoiceBridgeCoordinatorTests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)!
        tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("voicebridge-coordinator-tests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        if let suiteName {
            defaults?.removePersistentDomain(forName: suiteName)
        }
        if let tempDir {
            try? FileManager.default.removeItem(at: tempDir)
        }
        defaults = nil
        suiteName = nil
        tempDir = nil
        try super.tearDownWithError()
    }

    @MainActor
    func testStopAndUploadSendsLanguageHeaderForTurkishEnglishAndOmitsForAuto() async throws {
        let cases: [(DictationLanguage, String?)] = [
            (.turkish, "tr"),
            (.english, "en"),
            (.auto, nil),
        ]

        for (index, (language, expectedHeader)) in cases.enumerated() {
            let store = makeSettingsStore(language: language)
            let okResponse = makeHTTPResponse(statusCode: 200)
            let transport = CoordinatorMockHTTPTransport(handlers: [
                { _ in (Data(#"{"text":"hello"}"#.utf8), okResponse) },
            ])
            let clipURL = tempDir.appendingPathComponent("dictation-\(index).m4a")
            let coordinator = DictationCoordinator(
                settingsStore: store,
                client: DictationClient(transport: transport),
                recorder: CoordinatorMockRecorder(fileURL: clipURL),
                liveActivityManager: MockLiveActivityManager()
            )

            try await coordinator.startRecording()
            await coordinator.stopAndUpload()

            XCTAssertEqual(transport.recordedRequests.count, 1)
            XCTAssertEqual(
                transport.recordedRequests[0].value(forHTTPHeaderField: "X-VoiceBridge-Language"),
                expectedHeader
            )
            XCTAssertNil(coordinator.pendingRecordingURL)
            XCTAssertEqual(coordinator.lastStatusMessage, "Sent: hello")
        }
    }

    @MainActor
    func testRetryPendingRecordingSendsLanguageHeaderForTurkishEnglishAndOmitsForAuto() async throws {
        let cases: [(DictationLanguage, String?)] = [
            (.turkish, "tr"),
            (.english, "en"),
            (.auto, nil),
        ]

        for (index, (language, expectedHeader)) in cases.enumerated() {
            let store = makeSettingsStore(language: language)
            let failResponse = makeHTTPResponse(statusCode: 503)
            let okResponse = makeHTTPResponse(statusCode: 200)
            let transport = CoordinatorMockHTTPTransport(handlers: [
                { _ in (Data(), failResponse) },
                { _ in (Data(#"{"text":"retried"}"#.utf8), okResponse) },
            ])
            let clipURL = tempDir.appendingPathComponent("retry-\(index).m4a")
            let coordinator = DictationCoordinator(
                settingsStore: store,
                client: DictationClient(transport: transport),
                recorder: CoordinatorMockRecorder(fileURL: clipURL),
                liveActivityManager: MockLiveActivityManager()
            )

            try await coordinator.startRecording()
            await coordinator.stopAndUpload()

            XCTAssertEqual(coordinator.pendingRecordingURL?.path, clipURL.path)
            XCTAssertEqual(transport.recordedRequests.count, 1)
            XCTAssertEqual(
                transport.recordedRequests[0].value(forHTTPHeaderField: "X-VoiceBridge-Language"),
                expectedHeader
            )

            await coordinator.retryPendingRecording()

            XCTAssertNil(coordinator.pendingRecordingURL)
            XCTAssertEqual(transport.recordedRequests.count, 2)
            XCTAssertEqual(
                transport.recordedRequests[1].value(forHTTPHeaderField: "X-VoiceBridge-Language"),
                expectedHeader
            )
            XCTAssertEqual(coordinator.lastStatusMessage, "Sent: retried")
        }
    }

    @MainActor
    func testRetryPendingRecordingAfterRelaunchUsesRecordedLanguage() async throws {
        let store = makeSettingsStore(language: .turkish)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let firstTransport = CoordinatorMockHTTPTransport(handlers: [
            { _ in (Data(), failResponse) },
        ])
        let clipURL = tempDir.appendingPathComponent("relaunch-retry.m4a")
        let firstCoordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: firstTransport),
            recorder: CoordinatorMockRecorder(fileURL: clipURL),
            liveActivityManager: MockLiveActivityManager()
        )

        try await firstCoordinator.startRecording()
        await firstCoordinator.stopAndUpload()
        XCTAssertEqual(firstCoordinator.pendingRecordingURL?.path, clipURL.path)

        let reloadedStore = SettingsStore(
            userDefaults: defaults,
            tokenStore: CoordinatorInMemoryTokenStore(token: "test-token"),
            recordingsDirectory: tempDir
        )
        reloadedStore.language = .english
        let okResponse = makeHTTPResponse(statusCode: 200)
        let retryTransport = CoordinatorMockHTTPTransport(handlers: [
            { _ in (Data(#"{"text":"merhaba"}"#.utf8), okResponse) },
        ])
        let relaunchedCoordinator = DictationCoordinator(
            settingsStore: reloadedStore,
            client: DictationClient(transport: retryTransport),
            recorder: CoordinatorMockRecorder(fileURL: clipURL),
            liveActivityManager: MockLiveActivityManager()
        )

        XCTAssertEqual(relaunchedCoordinator.pendingRecordingURL?.path, clipURL.path)
        await relaunchedCoordinator.retryPendingRecording()

        XCTAssertNil(relaunchedCoordinator.pendingRecordingURL)
        XCTAssertEqual(retryTransport.recordedRequests.count, 1)
        XCTAssertEqual(
            retryTransport.recordedRequests[0].value(forHTTPHeaderField: "X-VoiceBridge-Language"),
            "tr"
        )
    }

    @MainActor
    func testRetryPendingRecordingUsesRecordedLanguageAfterPickerChanges() async throws {
        let store = makeSettingsStore(language: .turkish)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let okResponse = makeHTTPResponse(statusCode: 200)
        let transport = CoordinatorMockHTTPTransport(handlers: [
            { _ in (Data(), failResponse) },
            { _ in (Data(), failResponse) },
            { _ in (Data(#"{"text":"merhaba"}"#.utf8), okResponse) },
        ])
        let clipURL = tempDir.appendingPathComponent("retry-recorded-language.m4a")
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: CoordinatorMockRecorder(fileURL: clipURL),
            liveActivityManager: MockLiveActivityManager()
        )

        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        XCTAssertEqual(
            transport.recordedRequests[0].value(forHTTPHeaderField: "X-VoiceBridge-Language"),
            "tr"
        )

        store.language = .english
        await coordinator.retryPendingRecording()
        XCTAssertEqual(
            transport.recordedRequests[1].value(forHTTPHeaderField: "X-VoiceBridge-Language"),
            "tr"
        )
        XCTAssertEqual(coordinator.pendingRecordingURL?.path, clipURL.path)

        store.language = .auto
        await coordinator.retryPendingRecording()
        XCTAssertEqual(
            transport.recordedRequests[2].value(forHTTPHeaderField: "X-VoiceBridge-Language"),
            "tr"
        )
        XCTAssertNil(coordinator.pendingRecordingURL)
        XCTAssertEqual(coordinator.lastStatusMessage, "Sent: merhaba")
    }

    @MainActor
    func testSuccessfulNewRecordingKeepsOlderPendingRecordingLanguage() async throws {
        let store = makeSettingsStore(language: .turkish)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let okResponse = makeHTTPResponse(statusCode: 200)
        let transport = CoordinatorMockHTTPTransport(handlers: [
            { _ in (Data(), failResponse) },
            { _ in (Data(#"{"text":"hello"}"#.utf8), okResponse) },
            { _ in (Data(#"{"text":"merhaba"}"#.utf8), okResponse) },
        ])
        let olderClipURL = tempDir.appendingPathComponent("older.m4a")
        let newerClipURL = tempDir.appendingPathComponent("newer.m4a")
        let recorder = CoordinatorMockRecorder(fileURL: olderClipURL)
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: recorder,
            liveActivityManager: MockLiveActivityManager()
        )

        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        XCTAssertEqual(coordinator.pendingRecordingURL?.path, olderClipURL.path)

        store.language = .english
        recorder.nextFileURL = newerClipURL
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        XCTAssertEqual(
            transport.recordedRequests[1].value(forHTTPHeaderField: "X-VoiceBridge-Language"),
            "en"
        )
        XCTAssertEqual(coordinator.pendingRecordingURL?.path, olderClipURL.path)

        let relaunchedCoordinator = DictationCoordinator(
            settingsStore: SettingsStore(
                userDefaults: defaults,
                tokenStore: CoordinatorInMemoryTokenStore(token: "test-token"),
                recordingsDirectory: tempDir
            ),
            client: DictationClient(transport: transport),
            recorder: CoordinatorMockRecorder(fileURL: olderClipURL),
            liveActivityManager: MockLiveActivityManager()
        )
        XCTAssertEqual(relaunchedCoordinator.pendingRecordingURL?.path, olderClipURL.path)
        await relaunchedCoordinator.retryPendingRecording()

        XCTAssertEqual(transport.recordedRequests.count, 3)
        XCTAssertEqual(
            transport.recordedRequests[2].value(forHTTPHeaderField: "X-VoiceBridge-Language"),
            "tr"
        )
        XCTAssertNil(relaunchedCoordinator.pendingRecordingURL)
    }

    @MainActor
    func testRetryPendingRecordingSavedWithoutLanguageSendsNoHeader() async throws {
        let store = makeSettingsStore(language: .english)
        let clipURL = tempDir.appendingPathComponent("saved-before-language.m4a")
        try Data([0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70]).write(to: clipURL)
        store.pendingRecordingURL = clipURL

        let okResponse = makeHTTPResponse(statusCode: 200)
        let transport = CoordinatorMockHTTPTransport(handlers: [
            { _ in (Data(#"{"text":"hello"}"#.utf8), okResponse) },
        ])
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: CoordinatorMockRecorder(fileURL: clipURL),
            liveActivityManager: MockLiveActivityManager()
        )

        XCTAssertEqual(coordinator.pendingRecordingURL?.path, clipURL.path)
        await coordinator.retryPendingRecording()

        XCTAssertEqual(transport.recordedRequests.count, 1)
        XCTAssertNil(
            transport.recordedRequests[0].value(forHTTPHeaderField: "X-VoiceBridge-Language")
        )
        XCTAssertNil(coordinator.pendingRecordingURL)
    }

    private func makeSettingsStore(language: DictationLanguage) -> SettingsStore {
        let tokenStore = CoordinatorInMemoryTokenStore(token: "test-token")
        let store = SettingsStore(
            userDefaults: defaults,
            tokenStore: tokenStore,
            recordingsDirectory: tempDir
        )
        store.baseURLString = baseURL.absoluteString
        store.language = language
        return store
    }

    private func makeHTTPResponse(statusCode: Int) -> HTTPURLResponse {
        HTTPURLResponse(
            url: baseURL.appendingPathComponent("dictate"),
            statusCode: statusCode,
            httpVersion: "HTTP/1.1",
            headerFields: nil
        )!
    }
}
