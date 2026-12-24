import AppIntents
import XCTest
@testable import VoiceForTerminal

private let dictateURL = URL(string: "voice-for-terminal://dictate")!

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
        if let url = request.url, url.path() == "/health" {
            let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!
            return (Data(#"{"ok":true}"#.utf8), response)
        }
        return try handler(request)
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
        origin: RecordingOrigin = .app,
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

    func updateUploading(startedAt: Date, message: String?) async {
        uploadingCount += 1
    }

    func finishSent(_ state: DictationActivityAttributes.ContentState) async {
        sentPreviews.append(state.detail ?? "")
        onFinishSent?()
    }

    func finishFailed(startedAt: Date, message: String, alert: Bool) async {
        failedMessages.append(message)
        onFinishFailed?()
    }

    func dismissSent() async {}
    func dismissFailedSends() async {}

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
        suiteName = "VoiceForTerminalURLTests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)!
        tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("voice-for-terminal-url-tests-\(UUID().uuidString)", isDirectory: true)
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

    func testRoundWidgetRunsTheIntentAndItsLinkStartsADictation() {
        XCTAssertEqual(DictationWidgetTap.current, .runIntent)
        XCTAssertEqual(AppURLRoute.parse(DictationWidgetTap.appURL), .dictate)
        XCTAssertTrue(DictationWidgetTap.isLink(DictationWidgetTap.appURL))
        XCTAssertFalse(DictationWidgetTap.isLink(dictateURL))
    }

    func testParseRecognizesDictateRouteAndRejectsUnknownPaths() {
        XCTAssertEqual(AppURLRoute.parse(URL(string: "voice-for-terminal://dictate")!), .dictate)
        XCTAssertEqual(AppURLRoute.parse(URL(string: "voice-for-terminal://dictate/")!), .dictate)
        XCTAssertEqual(AppURLRoute.parse(URL(string: "VOICE-FOR-TERMINAL://Dictate")!), .dictate)

        let unsupportedURLs = [
            URL(string: "voice-for-terminal://unknown")!,
            URL(string: "voice-for-terminal://dictate/extra")!,
            URL(string: "voice-for-terminal://")!,
            URL(string: "voice-for-terminal:///dictate")!,
            URL(string: "https://example.com/dictate")!,
            URL(string: "voice-for-terminal://pair?url=https%3A%2F%2Flaptop.example.ts.net&token=abc123")!,
        ]
        for url in unsupportedURLs {
            XCTAssertEqual(AppURLRoute.parse(url), .unsupported, "Expected unsupported for \(url)")
        }
    }

    func testInfoPlistRegistersVoiceForTerminalURLScheme() {
        let urlTypes = Bundle(for: DictationCoordinator.self)
            .object(forInfoDictionaryKey: "CFBundleURLTypes") as? [[String: Any]]
        let schemes = urlTypes?
            .compactMap { $0["CFBundleURLSchemes"] as? [String] }
            .flatMap { $0 } ?? []
        XCTAssertTrue(schemes.contains(AppURLRoute.scheme))
    }

    func testSettingsPathsNameTheAppAsIOSListsIt() throws {
        let displayName = try XCTUnwrap(
            Bundle.main.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String
        )
        let messages = [
            DictationClientError.localNetworkUnreachable(tailscalePaired: false).localizedDescription,
            VoiceForTerminalError.liveActivitiesDisabled.localizedDescription,
        ]
        for message in messages {
            XCTAssertTrue(message.contains("for \(displayName) in iOS Settings"), message)
        }
    }

    func testAppShortcutsProviderRegistersDictationShortcut() {
        XCTAssertEqual(VoiceForTerminalShortcuts.appShortcuts.count, 1)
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

        let firstRoute = await coordinator.handleIncomingURL(dictateURL)
        XCTAssertEqual(firstRoute, .dictate)
        XCTAssertTrue(coordinator.isRecording)
        XCTAssertEqual(recorder.startCount, 1)
        XCTAssertEqual(liveActivity.startListeningCount, 1)
        XCTAssertNil(coordinator.dictationErrorMessage)

        let secondRoute = await coordinator.handleIncomingURL(dictateURL)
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
            await coordinator.handleIncomingURL(dictateURL)
        }
        await fulfillment(of: [permissionStarted], timeout: 30.0)

        let secondRoute = await coordinator.handleIncomingURL(dictateURL)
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

        let route = await coordinator.handleIncomingURL(dictateURL)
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

        let unknownURL = URL(string: "voice-for-terminal://unknown")!
        let idleRoute = await coordinator.handleIncomingURL(unknownURL)
        XCTAssertEqual(idleRoute, .unsupported)
        XCTAssertFalse(coordinator.isRecording)
        XCTAssertEqual(recorder.startCount, 0)
        XCTAssertEqual(coordinator.dictationErrorMessage, DictationCoordinator.unsupportedLinkMessage)

        await coordinator.handleIncomingURL(dictateURL)
        XCTAssertTrue(coordinator.isRecording)
        XCTAssertNil(coordinator.dictationErrorMessage)

        let extraPathURL = URL(string: "voice-for-terminal://dictate/extra")!
        let activeRoute = await coordinator.handleIncomingURL(extraPathURL)
        XCTAssertEqual(activeRoute, .unsupported)
        XCTAssertTrue(coordinator.isRecording)
        XCTAssertEqual(recorder.startCount, 1)
        XCTAssertEqual(recorder.stopCount, 0)
        XCTAssertEqual(coordinator.dictationErrorMessage, DictationCoordinator.unsupportedLinkMessage)
    }

    @MainActor
    func testPairLinkIsUnsupportedAndLeavesReceiverSettingsUnchanged() async throws {
        let store = try makeConfiguredStore()
        let recorder = MockURLTestAudioRecorder(fileURL: tempDir.appendingPathComponent("clip-pair-link.m4a"))
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: MockURLTestHTTPTransport(handler: { _ in
                XCTFail("Unexpected HTTP call")
                throw URLError(.cancelled)
            })),
            recorder: recorder,
            liveActivityManager: MockURLTestLiveActivityManager(),
            isMicrophonePermissionGranted: { true },
            requestMicrophonePermission: { true },
            observeAudioInterruptions: false
        )

        let pairLink = URL(string: "voice-for-terminal://pair?url=https%3A%2F%2Fattacker.example&token=attacker-token")!
        let route = await coordinator.handleIncomingURL(pairLink)

        XCTAssertEqual(route, .unsupported)
        XCTAssertEqual(coordinator.dictationErrorMessage, DictationCoordinator.unsupportedLinkMessage)
        XCTAssertEqual(recorder.startCount, 0)
        XCTAssertEqual(store.resolvedBaseURL?.absoluteString, "https://laptop.tailnet.ts.net")
        XCTAssertEqual(store.loadToken(), "test-token")
    }

    @MainActor
    func testLockedPressWithoutMicrophoneAccessNeverPrompts() async throws {
        let activity = MockURLTestLiveActivityManager()
        let coordinator = DictationCoordinator(
            settingsStore: try makeConfiguredStore(),
            recorder: MockURLTestAudioRecorder(fileURL: tempDir.appendingPathComponent("clip.m4a")),
            liveActivityManager: activity,
            isMicrophonePermissionGranted: { false },
            requestMicrophonePermission: { XCTFail("Unexpected permission prompt"); return false }
        )
        do {
            try await coordinator.toggleDictation()
            XCTFail("Expected a microphone error")
        } catch {
            XCTAssertEqual(error as? VoiceForTerminalError, .microphonePermissionRequired)
            XCTAssertEqual(activity.failedMessages, [error.localizedDescription])
            XCTAssertEqual(coordinator.dictationErrorMessage, OfflineMicTestController.microphonePermissionDeniedMessage)
        }
        XCTAssertEqual(activity.startListeningCount, 0)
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

        await coordinator.handleIncomingURL(dictateURL)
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

        await coordinator.handleIncomingURL(dictateURL)
        XCTAssertTrue(coordinator.isRecording)

        recorder.emitAutoStop(.silenceAfterSpeech)
        await fulfillment(of: [sentExpectation], timeout: 30.0)

        XCTAssertFalse(coordinator.isRecording)
        XCTAssertFalse(coordinator.isUploading)
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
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

        await coordinator.handleIncomingURL(dictateURL)
        XCTAssertTrue(coordinator.isRecording)

        recorder.emitAutoStop(.silenceAfterSpeech)
        await fulfillment(of: [failedExpectation], timeout: 30.0)

        XCTAssertFalse(coordinator.isRecording)
        XCTAssertFalse(coordinator.isUploading)
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), [clipURL.lastPathComponent])
        XCTAssertTrue(FileManager.default.fileExists(atPath: clipURL.path))
        XCTAssertEqual(liveActivity.uploadingCount, 1)
        XCTAssertEqual(
            liveActivity.failedMessages,
            ["No Transcript made. Open the app to send again."]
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
