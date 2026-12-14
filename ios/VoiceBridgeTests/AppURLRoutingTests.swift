import AppIntents
import XCTest
@testable import VoiceBridge

private final class InMemoryURLTestTokenStore: TokenStoring, @unchecked Sendable {
    private let lock = NSLock()
    private var storedToken: String?

    func loadToken() -> String? {
        lock.withLock { storedToken }
    }

    func saveToken(_ token: String) throws {
        lock.withLock {
            storedToken = token
        }
    }
}

private final class MockURLTestHTTPTransport: HTTPTransport, @unchecked Sendable {
    typealias Handler = @Sendable (URLRequest) throws -> (Data, URLResponse)

    private let handler: Handler

    init(handler: @escaping Handler) {
        self.handler = handler
    }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        try handler(request)
    }
}

@MainActor
private final class MockURLTestAudioRecorder: AudioRecording {
    var requiresMicrophonePermission: Bool = true
    var nextFileURL: URL
    var startError: Error?

    private(set) var startCount = 0
    private(set) var stopCount = 0
    private(set) var cancelCount = 0

    private var activeURL: URL?
    private var onAutoStop: (@MainActor (SilenceDetector.StopReason) -> Void)?

    init(fileURL: URL) {
        self.nextFileURL = fileURL
    }

    func startRecording(
        onAutoStop: @escaping @MainActor (SilenceDetector.StopReason) -> Void
    ) throws -> URL {
        startCount += 1
        if let startError {
            throw startError
        }
        try Data([0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70]).write(to: nextFileURL)
        activeURL = nextFileURL
        self.onAutoStop = onAutoStop
        return nextFileURL
    }

    func stopRecording() -> URL? {
        stopCount += 1
        let url = activeURL
        activeURL = nil
        onAutoStop = nil
        return url
    }

    func cancelRecording() {
        cancelCount += 1
        if let url = activeURL {
            try? FileManager.default.removeItem(at: url)
        }
        activeURL = nil
        onAutoStop = nil
    }

    func emitAutoStop(_ reason: SilenceDetector.StopReason) {
        let callback = onAutoStop
        onAutoStop = nil
        callback?(reason)
    }
}

@MainActor
private final class MockURLTestLiveActivityManager: LiveActivityManaging {
    var areActivitiesEnabled: Bool = true
    var onFinishSent: (@MainActor () -> Void)?
    var onFinishFailed: (@MainActor () -> Void)?

    private(set) var startListeningCount = 0
    private(set) var uploadingCount = 0
    private(set) var sentPreviews: [String] = []
    private(set) var failedMessages: [String] = []
    private(set) var endImmediatelyCount = 0

    func startListening(startedAt: Date) async throws {
        startListeningCount += 1
    }

    func updateUploading(startedAt: Date) async {
        uploadingCount += 1
    }

    func finishSent(startedAt: Date, preview: String) async {
        sentPreviews.append(preview)
        onFinishSent?()
    }

    func finishFailed(startedAt: Date, message: String) async {
        failedMessages.append(message)
        onFinishFailed?()
    }

    func endImmediately() async {
        endImmediatelyCount += 1
    }
}

final class AppURLRoutingTests: XCTestCase {
    private var suiteName: String!
    private var defaults: UserDefaults!
    private var tempDir: URL!

    override func setUpWithError() throws {
        try super.setUpWithError()
        suiteName = "VoiceBridgeURLTests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)!
        tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("voicebridge-url-tests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        if let suiteName {
            defaults?.removePersistentDomain(forName: suiteName)
        }
        defaults = nil
        suiteName = nil
        if let tempDir {
            try? FileManager.default.removeItem(at: tempDir)
        }
        tempDir = nil
        try super.tearDownWithError()
    }

    func testParseRecognizesDictateRouteAndRejectsUnknownPaths() {
        XCTAssertEqual(AppURLRoute.parse(URL(string: "voicebridge://dictate")!), .dictate)
        XCTAssertEqual(AppURLRoute.parse(URL(string: "voicebridge://dictate/")!), .dictate)
        XCTAssertEqual(AppURLRoute.parse(URL(string: "VOICEBRIDGE://Dictate")!), .dictate)

        let unsupportedURLs = [
            URL(string: "voicebridge://unknown")!,
            URL(string: "voicebridge://dictate/extra")!,
            URL(string: "voicebridge://")!,
            URL(string: "voicebridge:///dictate")!,
            URL(string: "https://example.com/dictate")!,
        ]
        for url in unsupportedURLs {
            XCTAssertEqual(AppURLRoute.parse(url), .unsupported, "Expected unsupported for \(url)")
        }
    }

    func testParsePairLinkValidAndIgnoresExtraParameters() {
        let basicURL = URL(
            string: "voicebridge://pair?url=https%3A%2F%2Flaptop.example.ts.net&token=abc123"
        )!
        XCTAssertEqual(
            AppURLRoute.parse(basicURL),
            .pair(PairingRequest(
                baseURL: URL(string: "https://laptop.example.ts.net")!,
                token: "abc123"
            ))
        )

        let extraParamsURL = URL(
            string: "VOICEBRIDGE://Pair/?url=https%3A%2F%2Flaptop.example.ts.net%3A8443%2F&token=tok%2B123%3D&v=1&extra=ignored"
        )!
        XCTAssertEqual(
            AppURLRoute.parse(extraParamsURL),
            .pair(PairingRequest(
                baseURL: URL(string: "https://laptop.example.ts.net:8443")!,
                token: "tok+123="
            ))
        )

        let localhostURL = URL(
            string: "voicebridge://pair?url=http%3A%2F%2Flocalhost%3A8765&token=local-token"
        )!
        XCTAssertEqual(
            AppURLRoute.parse(localhostURL),
            .pair(PairingRequest(
                baseURL: URL(string: "http://localhost:8765")!,
                token: "local-token"
            ))
        )
    }

    func testParsePairLinkRejectsMissingURLOrToken() {
        XCTAssertEqual(
            AppURLRoute.parse(URL(string: "voicebridge://pair")!),
            .invalidPair(AppURLRoute.missingPairURLMessage)
        )
        XCTAssertEqual(
            AppURLRoute.parse(URL(string: "voicebridge://pair?token=abc123")!),
            .invalidPair(AppURLRoute.missingPairURLMessage)
        )
        XCTAssertEqual(
            AppURLRoute.parse(URL(string: "voicebridge://pair?url=%20%20&token=abc123")!),
            .invalidPair(AppURLRoute.missingPairURLMessage)
        )
        XCTAssertEqual(
            AppURLRoute.parse(URL(string: "voicebridge://pair?url=https%3A%2F%2Flaptop.example.ts.net")!),
            .invalidPair(AppURLRoute.missingPairTokenMessage)
        )
        XCTAssertEqual(
            AppURLRoute.parse(URL(string: "voicebridge://pair?url=https%3A%2F%2Flaptop.example.ts.net&token=%20%20")!),
            .invalidPair(AppURLRoute.missingPairTokenMessage)
        )
        XCTAssertEqual(
            AppURLRoute.parse(URL(string: "voicebridge://pair/extra?url=https%3A%2F%2Flaptop.example.ts.net&token=abc123")!),
            .unsupported
        )
    }

    func testParsePairLinkRejectsPlainHTTPToNonLocalhost() {
        let rejectedURLs = [
            "voicebridge://pair?url=http%3A%2F%2Flaptop.example.ts.net&token=secret-token",
            "voicebridge://pair?url=http%3A%2F%2F100.101.102.103%3A8765&token=secret-token",
            "voicebridge://pair?url=http%3A%2F%2F192.168.1.20%3A8765&token=secret-token",
            "voicebridge://pair?url=http%3A%2F%2F127.0.0.1%3A8765&token=secret-token",
            "voicebridge://pair?url=ftp%3A%2F%2Flaptop.example.ts.net&token=secret-token",
        ]
        for raw in rejectedURLs {
            let route = AppURLRoute.parse(URL(string: raw)!)
            XCTAssertEqual(route, .invalidPair(AppURLRoute.invalidPairURLMessage), "Expected rejection for \(raw)")
            if case .invalidPair(let message) = route {
                XCTAssertFalse(message.contains("secret-token"))
            }
        }
    }

    func testPairingRequestRedactsTokenInDescriptions() {
        let request = PairingRequest(
            baseURL: URL(string: "https://laptop.example.ts.net")!,
            token: "super-secret-token"
        )
        XCTAssertEqual(request.displayServerAddress, "https://laptop.example.ts.net")
        XCTAssertFalse(request.description.contains("super-secret-token"))
        XCTAssertFalse(request.debugDescription.contains("super-secret-token"))
    }

    func testInfoPlistRegistersVoiceBridgeURLScheme() {
        let urlTypes = Bundle(for: DictationCoordinator.self)
            .object(forInfoDictionaryKey: "CFBundleURLTypes") as? [[String: Any]]
        let schemes = urlTypes?
            .compactMap { $0["CFBundleURLSchemes"] as? [String] }
            .flatMap { $0 } ?? []
        XCTAssertTrue(schemes.contains(AppURLRoute.scheme))
    }

    func testAppShortcutsProviderRegistersDictationShortcut() {
        XCTAssertEqual(VoiceBridgeShortcuts.appShortcuts.count, 1)
    }

    @MainActor
    func testDictateURLStartsOneRecordingAndRepeatWhileRecordingIsIgnored() async throws {
        let store = try makeConfiguredStore()
        let recorder = MockURLTestAudioRecorder(fileURL: tempDir.appendingPathComponent("clip-1.m4a"))
        let liveActivity = MockURLTestLiveActivityManager()
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: MockURLTestHTTPTransport(handler: { _ in
                XCTFail("Unexpected HTTP call")
                throw URLError(.cancelled)
            })),
            recorder: recorder,
            liveActivityManager: liveActivity,
            isMicrophonePermissionGranted: { true },
            requestMicrophonePermission: { true },
            observeAudioInterruptions: false
        )

        let firstRoute = await coordinator.handleIncomingURL(AppURLRoute.dictateURL)
        XCTAssertEqual(firstRoute, .dictate)
        XCTAssertTrue(coordinator.isRecording)
        XCTAssertEqual(recorder.startCount, 1)
        XCTAssertEqual(liveActivity.startListeningCount, 1)
        XCTAssertNil(coordinator.dictationErrorMessage)

        let secondRoute = await coordinator.handleIncomingURL(AppURLRoute.dictateURL)
        XCTAssertEqual(secondRoute, .dictate)
        XCTAssertTrue(coordinator.isRecording)
        XCTAssertEqual(recorder.startCount, 1)
        XCTAssertEqual(recorder.stopCount, 0)
        XCTAssertEqual(recorder.cancelCount, 0)
        XCTAssertEqual(liveActivity.startListeningCount, 1)
        XCTAssertNil(coordinator.dictationErrorMessage)
    }

    @MainActor
    func testSecondDictateURLWhileStartIsInFlightIsIgnored() async throws {
        let store = try makeConfiguredStore()
        let recorder = MockURLTestAudioRecorder(fileURL: tempDir.appendingPathComponent("clip-inflight.m4a"))
        let liveActivity = MockURLTestLiveActivityManager()

        var permissionCalls = 0
        var permissionContinuation: CheckedContinuation<Bool, Never>?
        let permissionStarted = expectation(description: "first permission check started")

        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: MockURLTestHTTPTransport(handler: { _ in
                XCTFail("Unexpected HTTP call")
                throw URLError(.cancelled)
            })),
            recorder: recorder,
            liveActivityManager: liveActivity,
            isMicrophonePermissionGranted: { true },
            requestMicrophonePermission: {
                permissionCalls += 1
                permissionStarted.fulfill()
                return await withCheckedContinuation { continuation in
                    permissionContinuation = continuation
                }
            },
            observeAudioInterruptions: false
        )

        let firstTask = Task {
            await coordinator.handleIncomingURL(AppURLRoute.dictateURL)
        }
        await fulfillment(of: [permissionStarted], timeout: 2.0)

        let secondRoute = await coordinator.handleIncomingURL(AppURLRoute.dictateURL)
        XCTAssertEqual(secondRoute, .dictate)
        XCTAssertEqual(permissionCalls, 1)

        permissionContinuation?.resume(returning: true)
        _ = await firstTask.value

        XCTAssertTrue(coordinator.isRecording)
        XCTAssertEqual(recorder.startCount, 1)
        XCTAssertEqual(liveActivity.startListeningCount, 1)
    }

    @MainActor
    func testDictateURLWithoutServerConfigurationShowsClearMessage() async {
        let store = SettingsStore(
            userDefaults: defaults,
            tokenStore: InMemoryURLTestTokenStore(),
            recordingsDirectory: tempDir
        )
        let recorder = MockURLTestAudioRecorder(fileURL: tempDir.appendingPathComponent("clip-unconfigured.m4a"))
        let liveActivity = MockURLTestLiveActivityManager()
        var permissionRequests = 0

        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: MockURLTestHTTPTransport(handler: { _ in
                XCTFail("Unexpected HTTP call")
                throw URLError(.cancelled)
            })),
            recorder: recorder,
            liveActivityManager: liveActivity,
            isMicrophonePermissionGranted: { false },
            requestMicrophonePermission: {
                permissionRequests += 1
                return true
            },
            observeAudioInterruptions: false
        )

        let route = await coordinator.handleIncomingURL(AppURLRoute.dictateURL)
        XCTAssertEqual(route, .dictate)
        XCTAssertFalse(coordinator.isRecording)
        XCTAssertEqual(recorder.startCount, 0)
        XCTAssertEqual(liveActivity.startListeningCount, 0)
        XCTAssertEqual(permissionRequests, 0)
        XCTAssertEqual(coordinator.dictationErrorMessage, DictationCoordinator.inAppNotConfiguredMessage)
    }

    @MainActor
    func testUnknownURLPathShowsMessageWithoutStartingOrStoppingRecording() async throws {
        let store = try makeConfiguredStore()
        let recorder = MockURLTestAudioRecorder(fileURL: tempDir.appendingPathComponent("clip-unknown.m4a"))
        let liveActivity = MockURLTestLiveActivityManager()
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: MockURLTestHTTPTransport(handler: { _ in
                XCTFail("Unexpected HTTP call")
                throw URLError(.cancelled)
            })),
            recorder: recorder,
            liveActivityManager: liveActivity,
            isMicrophonePermissionGranted: { true },
            requestMicrophonePermission: { true },
            observeAudioInterruptions: false
        )

        let unknownURL = URL(string: "voicebridge://unknown")!
        let idleRoute = await coordinator.handleIncomingURL(unknownURL)
        XCTAssertEqual(idleRoute, .unsupported)
        XCTAssertFalse(coordinator.isRecording)
        XCTAssertEqual(recorder.startCount, 0)
        XCTAssertEqual(coordinator.dictationErrorMessage, DictationCoordinator.unsupportedLinkMessage)

        await coordinator.handleIncomingURL(AppURLRoute.dictateURL)
        XCTAssertTrue(coordinator.isRecording)
        XCTAssertNil(coordinator.dictationErrorMessage)

        let extraPathURL = URL(string: "voicebridge://dictate/extra")!
        let activeRoute = await coordinator.handleIncomingURL(extraPathURL)
        XCTAssertEqual(activeRoute, .unsupported)
        XCTAssertTrue(coordinator.isRecording)
        XCTAssertEqual(recorder.startCount, 1)
        XCTAssertEqual(recorder.stopCount, 0)
        XCTAssertEqual(coordinator.dictationErrorMessage, DictationCoordinator.unsupportedLinkMessage)
    }

    @MainActor
    func testPairURLRequiresConfirmationBeforeReplacingExistingSettings() async throws {
        let store = try makeConfiguredStore()
        let recorder = MockURLTestAudioRecorder(fileURL: tempDir.appendingPathComponent("clip-pair.m4a"))
        let liveActivity = MockURLTestLiveActivityManager()
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: MockURLTestHTTPTransport(handler: { _ in
                XCTFail("Unexpected HTTP call")
                throw URLError(.cancelled)
            })),
            recorder: recorder,
            liveActivityManager: liveActivity,
            isMicrophonePermissionGranted: { true },
            requestMicrophonePermission: { true },
            observeAudioInterruptions: false
        )

        let pairURL = URL(
            string: "voicebridge://pair?url=https%3A%2F%2Fnew-laptop.example.ts.net&token=new-secret-token&v=1"
        )!
        let expectedRequest = PairingRequest(
            baseURL: URL(string: "https://new-laptop.example.ts.net")!,
            token: "new-secret-token"
        )

        let route = await coordinator.handleIncomingURL(pairURL)
        XCTAssertEqual(route, .pair(expectedRequest))
        XCTAssertEqual(coordinator.pendingPairingRequest, expectedRequest)
        XCTAssertFalse(coordinator.isRecording)
        XCTAssertEqual(recorder.startCount, 0)
        XCTAssertNil(coordinator.dictationErrorMessage)

        // Existing settings must not change until the user confirms.
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://laptop.tailnet.ts.net")
        XCTAssertEqual(store.loadToken(), "test-token")

        coordinator.cancelPendingPairing()
        XCTAssertNil(coordinator.pendingPairingRequest)
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://laptop.tailnet.ts.net")
        XCTAssertEqual(store.loadToken(), "test-token")

        await coordinator.handleIncomingURL(pairURL)
        XCTAssertEqual(coordinator.pendingPairingRequest, expectedRequest)

        let savedURL = try coordinator.confirmPendingPairing()
        XCTAssertEqual(savedURL?.absoluteString, "https://new-laptop.example.ts.net")
        XCTAssertNil(coordinator.pendingPairingRequest)
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://new-laptop.example.ts.net")
        XCTAssertEqual(store.loadToken(), "new-secret-token")
    }

    @MainActor
    func testInvalidPairURLShowsErrorWithoutChangingExistingSettings() async throws {
        let store = try makeConfiguredStore()
        let recorder = MockURLTestAudioRecorder(fileURL: tempDir.appendingPathComponent("clip-badpair.m4a"))
        let liveActivity = MockURLTestLiveActivityManager()
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: MockURLTestHTTPTransport(handler: { _ in
                XCTFail("Unexpected HTTP call")
                throw URLError(.cancelled)
            })),
            recorder: recorder,
            liveActivityManager: liveActivity,
            isMicrophonePermissionGranted: { true },
            requestMicrophonePermission: { true },
            observeAudioInterruptions: false
        )

        let badPairURL = URL(
            string: "voicebridge://pair?url=http%3A%2F%2Flaptop.example.ts.net&token=leaked-check-token"
        )!
        let route = await coordinator.handleIncomingURL(badPairURL)
        XCTAssertEqual(route, .invalidPair(AppURLRoute.invalidPairURLMessage))
        XCTAssertNil(coordinator.pendingPairingRequest)
        XCTAssertEqual(coordinator.dictationErrorMessage, AppURLRoute.invalidPairURLMessage)
        XCTAssertFalse(coordinator.dictationErrorMessage?.contains("leaked-check-token") ?? false)
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://laptop.tailnet.ts.net")
        XCTAssertEqual(store.loadToken(), "test-token")
    }

    @MainActor
    func testDictateURLWithDeniedMicrophonePermissionShowsClearMessage() async throws {
        let store = try makeConfiguredStore()
        let recorder = MockURLTestAudioRecorder(fileURL: tempDir.appendingPathComponent("clip-denied.m4a"))
        let liveActivity = MockURLTestLiveActivityManager()
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: MockURLTestHTTPTransport(handler: { _ in
                XCTFail("Unexpected HTTP call")
                throw URLError(.cancelled)
            })),
            recorder: recorder,
            liveActivityManager: liveActivity,
            isMicrophonePermissionGranted: { false },
            requestMicrophonePermission: { false },
            observeAudioInterruptions: false
        )

        await coordinator.handleIncomingURL(AppURLRoute.dictateURL)
        XCTAssertFalse(coordinator.isRecording)
        XCTAssertEqual(recorder.startCount, 0)
        XCTAssertEqual(liveActivity.startListeningCount, 0)
        XCTAssertEqual(
            coordinator.dictationErrorMessage,
            OfflineMicTestController.microphonePermissionDeniedMessage
        )
    }

    @MainActor
    func testDictateURLAutoStopUploadsAndUpdatesLiveActivityOnSuccess() async throws {
        let store = try makeConfiguredStore()
        let clipURL = tempDir.appendingPathComponent("clip-success.m4a")
        let recorder = MockURLTestAudioRecorder(fileURL: clipURL)
        let liveActivity = MockURLTestLiveActivityManager()
        let sentExpectation = expectation(description: "live activity finished sent")
        liveActivity.onFinishSent = {
            sentExpectation.fulfill()
        }

        let transport = MockURLTestHTTPTransport { request in
            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 200,
                httpVersion: nil,
                headerFields: nil
            )!
            return (Data(#"{"text":"hello laptop"}"#.utf8), response)
        }

        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: recorder,
            liveActivityManager: liveActivity,
            isMicrophonePermissionGranted: { true },
            requestMicrophonePermission: { true },
            observeAudioInterruptions: false
        )

        await coordinator.handleIncomingURL(AppURLRoute.dictateURL)
        XCTAssertTrue(coordinator.isRecording)

        recorder.emitAutoStop(.silenceAfterSpeech)
        await fulfillment(of: [sentExpectation], timeout: 2.0)

        XCTAssertFalse(coordinator.isRecording)
        XCTAssertFalse(coordinator.isUploading)
        XCTAssertNil(coordinator.pendingRecordingURL)
        XCTAssertEqual(coordinator.lastStatusMessage, "Sent: hello laptop")
        XCTAssertEqual(liveActivity.uploadingCount, 1)
        XCTAssertEqual(liveActivity.sentPreviews, ["hello laptop"])
        XCTAssertFalse(FileManager.default.fileExists(atPath: clipURL.path))
    }

    @MainActor
    func testDictateURLAutoStopRetainsRecordingOnUploadFailure() async throws {
        let store = try makeConfiguredStore()
        let clipURL = tempDir.appendingPathComponent("clip-failed.m4a")
        let recorder = MockURLTestAudioRecorder(fileURL: clipURL)
        let liveActivity = MockURLTestLiveActivityManager()
        let failedExpectation = expectation(description: "live activity finished failed")
        liveActivity.onFinishFailed = {
            failedExpectation.fulfill()
        }

        let transport = MockURLTestHTTPTransport { request in
            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 503,
                httpVersion: nil,
                headerFields: nil
            )!
            return (Data(), response)
        }

        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: recorder,
            liveActivityManager: liveActivity,
            isMicrophonePermissionGranted: { true },
            requestMicrophonePermission: { true },
            observeAudioInterruptions: false
        )

        await coordinator.handleIncomingURL(AppURLRoute.dictateURL)
        XCTAssertTrue(coordinator.isRecording)

        recorder.emitAutoStop(.silenceAfterSpeech)
        await fulfillment(of: [failedExpectation], timeout: 2.0)

        XCTAssertFalse(coordinator.isRecording)
        XCTAssertFalse(coordinator.isUploading)
        XCTAssertEqual(coordinator.pendingRecordingURL, clipURL)
        XCTAssertTrue(FileManager.default.fileExists(atPath: clipURL.path))
        XCTAssertEqual(liveActivity.uploadingCount, 1)
        XCTAssertEqual(
            liveActivity.failedMessages,
            [DictationClientError.transcriptionFailed.localizedDescription]
        )
    }

    private func makeConfiguredStore() throws -> SettingsStore {
        let store = SettingsStore(
            userDefaults: defaults,
            tokenStore: InMemoryURLTestTokenStore(),
            recordingsDirectory: tempDir
        )
        store.baseURLString = "https://laptop.tailnet.ts.net"
        try store.saveToken("test-token")
        return store
    }
}
