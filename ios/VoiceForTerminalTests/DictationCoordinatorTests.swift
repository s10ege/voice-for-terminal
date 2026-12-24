import ActivityKit
import AVFoundation
import Security
import SwiftUI
import UIKit
import XCTest
@testable import VoiceForTerminal

private final class CoordinatorInMemoryTokenStore: TokenStoring, @unchecked Sendable {
    private let lock = NSLock()
    private var storedToken: String?

    init(token: String? = "test-bearer-token") {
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
    typealias Handler = @Sendable (URLRequest) async throws -> (Data, URLResponse)

    private let lock = NSLock()
    private var handlers: [Handler]
    private var defaultHandler: Handler?
    /// Every request but `/health`.
    private(set) var recordedRequests: [URLRequest] = []
    /// The reply to `/health`, by default the one of an older Receiver.
    var healthReply: @Sendable (URLRequest) -> Data = { _ in Data(#"{"ok":true}"#.utf8) }

    var requestCount: Int {
        lock.withLock { recordedRequests.count }
    }

    init(handlers: [Handler]) {
        self.handlers = handlers
    }

    init(defaultHandler: @escaping Handler) {
        self.handlers = []
        self.defaultHandler = defaultHandler
    }

    func setDefaultHandler(_ handler: @escaping Handler) {
        lock.withLock {
            self.handlers = []
            self.defaultHandler = handler
        }
    }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        if let url = request.url, url.path() == "/health" {
            let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!
            return (healthReply(request), response)
        }
        let handler: Handler = lock.withLock {
            recordedRequests.append(request)
            if !handlers.isEmpty {
                return handlers.removeFirst()
            }
            if let defaultHandler {
                return defaultHandler
            }
            preconditionFailure("Unexpected HTTP request #\(recordedRequests.count)")
        }
        return try await handler(request)
    }
}

@MainActor
private final class CoordinatorTestIdleTimerController: IdleTimerControlling {
    var isIdleTimerDisabled: Bool {
        didSet {
            assignedValues.append(isIdleTimerDisabled)
        }
    }
    private(set) var assignedValues: [Bool] = []

    init(initialValue: Bool = false) {
        self.isIdleTimerDisabled = initialValue
    }
}

@MainActor
private final class CoordinatorTestLiveActivityManager: LiveActivityManaging {
    var areActivitiesEnabled: Bool = true
    var startError: Error?
    var onStartListening: (@MainActor () async throws -> Void)?
    var onFinishFailed: (@MainActor () async -> Void)?

    private(set) var startListeningCount = 0
    private(set) var updateUploadingCount = 0
    private(set) var uploadMessage: String?
    private(set) var finishSentCount = 0
    private(set) var finishFailedCount = 0
    private(set) var dismissSentCount = 0
    private(set) var dismissFailedSendsCount = 0
    private(set) var endImmediatelyCount = 0
    private(set) var lastSentState: DictationActivityAttributes.ContentState?
    var lastSentPreview: String? { lastSentState?.detail }
    private(set) var lastFailedMessage: String?
    private(set) var alerted = false

    func startListening(startedAt: Date) async throws {
        startListeningCount += 1
        if let onStartListening {
            try await onStartListening()
        }
        if let startError {
            throw startError
        }
    }

    func updateUploading(startedAt: Date, message: String?) async {
        updateUploadingCount += 1
        uploadMessage = message
    }

    func finishSent(_ state: DictationActivityAttributes.ContentState) async {
        finishSentCount += 1
        lastSentState = state
    }

    func finishFailed(startedAt: Date, message: String, alert: Bool) async {
        finishFailedCount += 1
        lastFailedMessage = message
        alerted = alert
        if let onFinishFailed {
            await onFinishFailed()
        }
    }

    func dismissSent() async {
        dismissSentCount += 1
    }

    func dismissFailedSends() async {
        dismissFailedSendsCount += 1
    }

    func endImmediately() async {
        endImmediatelyCount += 1
    }
}

@MainActor
private final class CoordinatorTestRecorder: AudioRecording {
    var requiresMicrophonePermission: Bool { false }
    var startError: Error?
    var returnNilOnStop = false
    var nextFileURL: URL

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
        return returnNilOnStop ? nil : url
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
private final class ScenePhaseTestMicRecorder: MeteredAudioRecording {
    var currentDuration: TimeInterval = 0
    var nextFileURL: URL
    private(set) var cancelCount = 0
    private(set) var lastDeactivateSession: Bool?
    private var activeURL: URL?

    init(fileURL: URL) {
        self.nextFileURL = fileURL
    }

    func startRecording(
        onMeter: @escaping @MainActor (_ powerDB: Float, _ duration: TimeInterval) -> Void,
        onAutoStop: @escaping @MainActor (SilenceDetector.StopReason) -> Void
    ) throws -> URL {
        try Data([0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70]).write(to: nextFileURL)
        activeURL = nextFileURL
        return nextFileURL
    }

    func stopRecording(deactivateSession: Bool) -> URL? {
        lastDeactivateSession = deactivateSession
        let url = activeURL
        activeURL = nil
        return url
    }

    func cancelRecording(deactivateSession: Bool) {
        cancelCount += 1
        lastDeactivateSession = deactivateSession
        if let url = activeURL {
            try? FileManager.default.removeItem(at: url)
        }
        activeURL = nil
    }
}

@MainActor
private final class ScenePhaseTestAudioPlayer: AudioPlaying {
    func startPlaying(url: URL, onFinish: @escaping @MainActor (Bool) -> Void) throws {}
    func stopPlaying(deactivateSession: Bool) {}
}

/// Holds an HTTP request open until the test lets it finish, to model an upload the app is
/// killed in the middle of.
private final class UploadGate: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<Void, Never>?
    private var isOpen = false

    func wait() async {
        await withCheckedContinuation { (waiter: CheckedContinuation<Void, Never>) in
            let resumeNow = lock.withLock { () -> Bool in
                if isOpen { return true }
                continuation = waiter
                return false
            }
            if resumeNow { waiter.resume() }
        }
    }

    func open() {
        let waiter = lock.withLock { () -> CheckedContinuation<Void, Never>? in
            isOpen = true
            let waiter = continuation
            continuation = nil
            return waiter
        }
        waiter?.resume()
    }
}

private final class TestClock: @unchecked Sendable {
    private let lock = NSLock()
    private var current: Date

    init(_ start: Date) { current = start }

    var date: Date { lock.withLock { current } }

    func advance(by seconds: TimeInterval) {
        lock.withLock { current = current.addingTimeInterval(seconds) }
    }
}

@MainActor
private final class StartTaskBox {
    var task: Task<Void, Error>?
}

final class DictationCoordinatorTests: XCTestCase {
    private let baseURL = URL(string: "https://laptop.tailnet.ts.net")!
    private var suiteName: String!
    private var defaults: UserDefaults!
    private var tempDir: URL!

    override func setUpWithError() throws {
        try super.setUpWithError()
        suiteName = "VoiceForTerminalCoordinatorTests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)!
        tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("voice-for-terminal-coordinator-tests-\(UUID().uuidString)", isDirectory: true)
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

    // MARK: - Language propagation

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
                recorder: CoordinatorTestRecorder(fileURL: clipURL),
                liveActivityManager: CoordinatorTestLiveActivityManager()
            )

            try await coordinator.startRecording()
            await coordinator.stopAndUpload()

            XCTAssertEqual(transport.recordedRequests.count, 1)
            XCTAssertEqual(
                transport.recordedRequests[0].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
                expectedHeader
            )
            XCTAssertTrue(coordinator.unsentClips.isEmpty)
            XCTAssertEqual(coordinator.lastStatusMessage, "Sent: hello")
        }
    }

    @MainActor
    func testRetryUnsentClipSendsLanguageHeaderForTurkishEnglishAndOmitsForAuto() async throws {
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
                recorder: CoordinatorTestRecorder(fileURL: clipURL),
                liveActivityManager: CoordinatorTestLiveActivityManager()
            )

            try await coordinator.startRecording()
            await coordinator.stopAndUpload()

            XCTAssertEqual(coordinator.unsentClips.map(\.fileName), [clipURL.lastPathComponent])
            XCTAssertEqual(transport.recordedRequests.count, 1)
            XCTAssertEqual(
                transport.recordedRequests[0].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
                expectedHeader
            )

            await coordinator.retryUnsentClip(coordinator.unsentClips[0])

            XCTAssertTrue(coordinator.unsentClips.isEmpty)
            XCTAssertEqual(transport.recordedRequests.count, 2)
            XCTAssertEqual(
                transport.recordedRequests[1].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
                expectedHeader
            )
            XCTAssertEqual(coordinator.lastStatusMessage, "Sent: retried")
        }
    }

    @MainActor
    func testRetryUnsentClipAfterRelaunchUsesRecordedLanguage() async throws {
        let store = makeSettingsStore(language: .turkish)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let firstTransport = CoordinatorMockHTTPTransport(handlers: [
            { _ in (Data(), failResponse) },
        ])
        let clipURL = tempDir.appendingPathComponent("relaunch-retry.m4a")
        let firstCoordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: firstTransport),
            recorder: CoordinatorTestRecorder(fileURL: clipURL),
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )

        try await firstCoordinator.startRecording()
        await firstCoordinator.stopAndUpload()
        XCTAssertEqual(firstCoordinator.unsentClips.map(\.fileName), [clipURL.lastPathComponent])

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
            recorder: CoordinatorTestRecorder(fileURL: clipURL),
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )

        XCTAssertEqual(relaunchedCoordinator.unsentClips.map(\.fileName), [clipURL.lastPathComponent])
        await relaunchedCoordinator.retryUnsentClip(relaunchedCoordinator.unsentClips[0])

        XCTAssertTrue(relaunchedCoordinator.unsentClips.isEmpty)
        XCTAssertEqual(retryTransport.recordedRequests.count, 1)
        XCTAssertEqual(
            retryTransport.recordedRequests[0].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
            "tr"
        )
    }

    @MainActor
    func testRetryUnsentClipUsesRecordedLanguageAfterPickerChanges() async throws {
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
            recorder: CoordinatorTestRecorder(fileURL: clipURL),
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )

        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        XCTAssertEqual(
            transport.recordedRequests[0].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
            "tr"
        )

        store.language = .english
        await coordinator.retryUnsentClip(coordinator.unsentClips[0])
        XCTAssertEqual(
            transport.recordedRequests[1].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
            "tr"
        )
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), [clipURL.lastPathComponent])

        store.language = .auto
        await coordinator.retryUnsentClip(coordinator.unsentClips[0])
        XCTAssertEqual(
            transport.recordedRequests[2].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
            "tr"
        )
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
        XCTAssertEqual(coordinator.lastStatusMessage, "Sent: merhaba")
    }

    @MainActor
    func testSuccessfulNewRecordingKeepsOlderUnsentClipLanguage() async throws {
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
        let recorder = CoordinatorTestRecorder(fileURL: olderClipURL)
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: recorder,
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )

        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), [olderClipURL.lastPathComponent])

        store.language = .english
        recorder.nextFileURL = newerClipURL
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        XCTAssertEqual(
            transport.recordedRequests[1].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
            "en"
        )
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), [olderClipURL.lastPathComponent])

        let relaunchedCoordinator = DictationCoordinator(
            settingsStore: SettingsStore(
                userDefaults: defaults,
                tokenStore: CoordinatorInMemoryTokenStore(token: "test-token"),
                recordingsDirectory: tempDir
            ),
            client: DictationClient(transport: transport),
            recorder: CoordinatorTestRecorder(fileURL: olderClipURL),
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )
        XCTAssertEqual(relaunchedCoordinator.unsentClips.map(\.fileName), [olderClipURL.lastPathComponent])
        await relaunchedCoordinator.retryUnsentClip(relaunchedCoordinator.unsentClips[0])

        XCTAssertEqual(transport.recordedRequests.count, 3)
        XCTAssertEqual(
            transport.recordedRequests[2].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
            "tr"
        )
        XCTAssertTrue(relaunchedCoordinator.unsentClips.isEmpty)
    }

    @MainActor
    func testRetryUnsentClipSavedWithoutLanguageSendsNoHeader() async throws {
        let store = makeSettingsStore(language: .english)
        let clipURL = tempDir.appendingPathComponent("saved-before-language.m4a")
        try Data([0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70]).write(to: clipURL)
        defaults.set(clipURL.lastPathComponent, forKey: "voice-for-terminal.pendingRecordingFileName")

        let okResponse = makeHTTPResponse(statusCode: 200)
        let transport = CoordinatorMockHTTPTransport(handlers: [
            { _ in (Data(#"{"text":"hello"}"#.utf8), okResponse) },
        ])
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: CoordinatorTestRecorder(fileURL: clipURL),
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )

        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), [clipURL.lastPathComponent])
        await coordinator.retryUnsentClip(coordinator.unsentClips[0])

        XCTAssertEqual(transport.recordedRequests.count, 1)
        XCTAssertNil(
            transport.recordedRequests[0].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language")
        )
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
    }

    // MARK: - Unsent Clips

    @MainActor
    func testFailedSecondUploadKeepsEarlierUnsentClip() async throws {
        let store = makeSettingsStore(language: .turkish)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let okResponse = makeHTTPResponse(statusCode: 200)
        let transport = CoordinatorMockHTTPTransport(handlers: [
            { _ in (Data(), failResponse) },
            { _ in (Data(), failResponse) },
            { _ in (Data(#"{"text":"merhaba"}"#.utf8), okResponse) },
            { _ in (Data(#"{"text":"hello"}"#.utf8), okResponse) },
        ])
        let olderClipURL = tempDir.appendingPathComponent("older.m4a")
        let newerClipURL = tempDir.appendingPathComponent("newer.m4a")
        let recorder = CoordinatorTestRecorder(fileURL: olderClipURL)
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: recorder,
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )

        try await coordinator.startRecording()
        await coordinator.stopAndUpload()

        store.language = .english
        recorder.nextFileURL = newerClipURL
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()

        XCTAssertTrue(FileManager.default.fileExists(atPath: olderClipURL.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: newerClipURL.path))
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), ["older.m4a", "newer.m4a"])
        XCTAssertEqual(coordinator.unsentClips.map(\.language), [.turkish, .english])
        XCTAssertEqual(store.unsentClips, coordinator.unsentClips)

        await coordinator.retryUnsentClip(coordinator.unsentClips[0])
        XCTAssertEqual(
            transport.recordedRequests[2].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
            "tr"
        )
        XCTAssertFalse(FileManager.default.fileExists(atPath: olderClipURL.path))
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), ["newer.m4a"])

        await coordinator.retryUnsentClip(coordinator.unsentClips[0])
        XCTAssertEqual(
            transport.recordedRequests[3].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
            "en"
        )
        XCTAssertFalse(FileManager.default.fileExists(atPath: newerClipURL.path))
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
        XCTAssertTrue(store.unsentClips.isEmpty)
    }

    @MainActor
    func testRelaunchDuringInterruptedSecondUploadKeepsEarlierUnsentClip() async throws {
        let store = makeSettingsStore(language: .turkish)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let gate = UploadGate()
        let transport = CoordinatorMockHTTPTransport(handlers: [
            { _ in (Data(), failResponse) },
            { _ in
                await gate.wait()
                throw URLError(.networkConnectionLost)
            },
        ])
        let olderClipURL = tempDir.appendingPathComponent("older.m4a")
        let newerClipURL = tempDir.appendingPathComponent("newer.m4a")
        let recorder = CoordinatorTestRecorder(fileURL: olderClipURL)
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: recorder,
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )

        try await coordinator.startRecording()
        await coordinator.stopAndUpload()

        store.language = .english
        recorder.nextFileURL = newerClipURL
        try await coordinator.startRecording()
        let interruptedUpload = Task { @MainActor in await coordinator.stopAndUpload() }
        await waitUntil { coordinator.isUploading }
        XCTAssertTrue(coordinator.isUploading)

        // The app is killed here: a new launch reads only what was persisted.
        let relaunchedStore = SettingsStore(
            userDefaults: defaults,
            tokenStore: CoordinatorInMemoryTokenStore(token: "test-token"),
            recordingsDirectory: tempDir
        )
        let okResponse = makeHTTPResponse(statusCode: 200)
        let relaunchTransport = CoordinatorMockHTTPTransport(handlers: [
            { _ in (Data(#"{"text":"merhaba"}"#.utf8), okResponse) },
        ])
        let relaunchedCoordinator = DictationCoordinator(
            settingsStore: relaunchedStore,
            client: DictationClient(transport: relaunchTransport),
            recorder: CoordinatorTestRecorder(fileURL: olderClipURL),
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )

        XCTAssertTrue(FileManager.default.fileExists(atPath: olderClipURL.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: newerClipURL.path))
        XCTAssertEqual(relaunchedStore.unsentClips.map(\.fileName), ["older.m4a", "newer.m4a"])
        XCTAssertEqual(relaunchedStore.unsentClips.map(\.language), [.turkish, .english])
        XCTAssertEqual(relaunchedCoordinator.unsentClips, relaunchedStore.unsentClips)

        await relaunchedCoordinator.retryUnsentClip(relaunchedCoordinator.unsentClips[0])
        XCTAssertEqual(
            relaunchTransport.recordedRequests[0].value(forHTTPHeaderField: "X-Voice-For-Terminal-Language"),
            "tr"
        )

        gate.open()
        await interruptedUpload.value
        XCTAssertTrue(FileManager.default.fileExists(atPath: newerClipURL.path))
        XCTAssertEqual(
            SettingsStore(
                userDefaults: defaults,
                tokenStore: CoordinatorInMemoryTokenStore(token: "test-token"),
                recordingsDirectory: tempDir
            ).unsentClips.map(\.fileName),
            ["newer.m4a"]
        )
    }

    @MainActor
    func testDiscardUnsentClipRemovesOnlyThatClip() async throws {
        let store = makeSettingsStore(language: .auto)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let transport = CoordinatorMockHTTPTransport(defaultHandler: { _ in (Data(), failResponse) })
        let olderClipURL = tempDir.appendingPathComponent("older.m4a")
        let newerClipURL = tempDir.appendingPathComponent("newer.m4a")
        let recorder = CoordinatorTestRecorder(fileURL: olderClipURL)
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: recorder,
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        recorder.nextFileURL = newerClipURL
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()

        coordinator.discardUnsentClip(coordinator.unsentClips[0])

        XCTAssertFalse(FileManager.default.fileExists(atPath: olderClipURL.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: newerClipURL.path))
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), ["newer.m4a"])
        XCTAssertEqual(store.unsentClips.map(\.fileName), ["newer.m4a"])
    }

    @MainActor
    func testUnsentClipIsDeletedOneHourAfterItWasSaved() async throws {
        let store = makeSettingsStore(language: .auto)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let transport = CoordinatorMockHTTPTransport(defaultHandler: { _ in (Data(), failResponse) })
        let clock = TestClock(Date(timeIntervalSince1970: 1_000_000))
        let olderClipURL = tempDir.appendingPathComponent("older.m4a")
        let newerClipURL = tempDir.appendingPathComponent("newer.m4a")
        let recorder = CoordinatorTestRecorder(fileURL: olderClipURL)
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: recorder,
            liveActivityManager: CoordinatorTestLiveActivityManager(),
            now: { clock.date }
        )
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()

        clock.advance(by: 30 * 60)
        recorder.nextFileURL = newerClipURL
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()

        clock.advance(by: 30 * 60 - 1)
        coordinator.pruneUnsentClips()
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), ["older.m4a", "newer.m4a"])
        XCTAssertTrue(FileManager.default.fileExists(atPath: olderClipURL.path))

        clock.advance(by: 1)
        coordinator.pruneUnsentClips()
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), ["newer.m4a"])
        XCTAssertEqual(store.unsentClips.map(\.fileName), ["newer.m4a"])
        XCTAssertFalse(FileManager.default.fileExists(atPath: olderClipURL.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: newerClipURL.path))

        clock.advance(by: 30 * 60)
        coordinator.pruneUnsentClips()
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
        XCTAssertTrue(store.unsentClips.isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: newerClipURL.path))
    }

    @MainActor
    func testUnsentClipSurvivesRestartWithinAnHourAndExpiryIsFoundAtLaunch() async throws {
        let store = makeSettingsStore(language: .turkish)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let transport = CoordinatorMockHTTPTransport(defaultHandler: { _ in (Data(), failResponse) })
        let clock = TestClock(Date(timeIntervalSince1970: 1_000_000))
        let clipURL = tempDir.appendingPathComponent("clip.m4a")
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: CoordinatorTestRecorder(fileURL: clipURL),
            liveActivityManager: CoordinatorTestLiveActivityManager(),
            now: { clock.date }
        )
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()

        func launch() -> (DictationCoordinator, SettingsStore) {
            let launchedStore = SettingsStore(
                userDefaults: defaults,
                tokenStore: CoordinatorInMemoryTokenStore(token: "test-token"),
                recordingsDirectory: tempDir
            )
            let launched = DictationCoordinator(
                settingsStore: launchedStore,
                client: DictationClient(transport: transport),
                recorder: CoordinatorTestRecorder(fileURL: clipURL),
                liveActivityManager: CoordinatorTestLiveActivityManager(),
                now: { clock.date }
            )
            return (launched, launchedStore)
        }

        clock.advance(by: 59 * 60)
        let (earlyLaunch, _) = launch()
        XCTAssertEqual(earlyLaunch.unsentClips.map(\.fileName), ["clip.m4a"])
        XCTAssertEqual(earlyLaunch.unsentClips.map(\.language), [.turkish])
        XCTAssertTrue(FileManager.default.fileExists(atPath: clipURL.path))

        clock.advance(by: 60)
        let (lateLaunch, lateStore) = launch()
        XCTAssertTrue(lateLaunch.unsentClips.isEmpty)
        XCTAssertTrue(lateStore.unsentClips.isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: clipURL.path))
    }

    @MainActor
    func testExpiredUnsentClipIsDeletedInsteadOfSentOnRetry() async throws {
        let store = makeSettingsStore(language: .auto)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let transport = CoordinatorMockHTTPTransport(defaultHandler: { _ in (Data(), failResponse) })
        let clock = TestClock(Date(timeIntervalSince1970: 1_000_000))
        let clipURL = tempDir.appendingPathComponent("clip.m4a")
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: CoordinatorTestRecorder(fileURL: clipURL),
            liveActivityManager: CoordinatorTestLiveActivityManager(),
            now: { clock.date }
        )
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        XCTAssertEqual(coordinator.unsentClips.count, 1)

        clock.advance(by: 60 * 60)
        await coordinator.retryUnsentClip(coordinator.unsentClips[0])

        XCTAssertEqual(transport.requestCount, 1)
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
        XCTAssertTrue(store.unsentClips.isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: clipURL.path))
    }

    @MainActor
    func testStartingADictationDeletesExpiredUnsentClip() async throws {
        let store = makeSettingsStore(language: .auto)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let transport = CoordinatorMockHTTPTransport(defaultHandler: { _ in (Data(), failResponse) })
        let clock = TestClock(Date(timeIntervalSince1970: 1_000_000))
        let olderClipURL = tempDir.appendingPathComponent("older.m4a")
        let recorder = CoordinatorTestRecorder(fileURL: olderClipURL)
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: recorder,
            liveActivityManager: CoordinatorTestLiveActivityManager(),
            now: { clock.date }
        )
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        XCTAssertTrue(FileManager.default.fileExists(atPath: olderClipURL.path))

        clock.advance(by: 60 * 60)
        recorder.nextFileURL = tempDir.appendingPathComponent("newer.m4a")
        try await coordinator.startRecording()

        XCTAssertTrue(coordinator.isRecording)
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
        XCTAssertTrue(store.unsentClips.isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: olderClipURL.path))
        await coordinator.stopAndUpload()
    }

    @MainActor
    func testRetryThatFailsAfterTheHourDeletesTheClip() async throws {
        let store = makeSettingsStore(language: .auto)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let clock = TestClock(Date(timeIntervalSince1970: 1_000_000))
        let transport = CoordinatorMockHTTPTransport(handlers: [
            { _ in (Data(), failResponse) },
            { _ in
                clock.advance(by: 60)
                return (Data(), failResponse)
            },
        ])
        let clipURL = tempDir.appendingPathComponent("clip.m4a")
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: CoordinatorTestRecorder(fileURL: clipURL),
            liveActivityManager: CoordinatorTestLiveActivityManager(),
            now: { clock.date }
        )
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()

        clock.advance(by: 59 * 60)
        await coordinator.retryUnsentClip(coordinator.unsentClips[0])

        XCTAssertEqual(transport.requestCount, 2)
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
        XCTAssertTrue(store.unsentClips.isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: clipURL.path))
    }

    @MainActor
    func testNewRecordingIsListedOnlyAfterItsUploadFailsAndStaysListedDuringRetry() async throws {
        let store = makeSettingsStore(language: .auto)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let okResponse = makeHTTPResponse(statusCode: 200)
        let firstGate = UploadGate()
        let retryGate = UploadGate()
        let transport = CoordinatorMockHTTPTransport(handlers: [
            { _ in
                await firstGate.wait()
                return (Data(), failResponse)
            },
            { _ in
                await retryGate.wait()
                return (Data(#"{"text":"hello"}"#.utf8), okResponse)
            },
        ])
        let clipURL = tempDir.appendingPathComponent("clip.m4a")
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: CoordinatorTestRecorder(fileURL: clipURL),
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )

        try await coordinator.startRecording()
        let upload = Task { @MainActor in await coordinator.stopAndUpload() }
        await waitUntil { coordinator.isUploading }
        coordinator.pruneUnsentClips()
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
        XCTAssertEqual(store.unsentClips.map(\.fileName), ["clip.m4a"])

        firstGate.open()
        await upload.value
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), ["clip.m4a"])

        let clip = coordinator.unsentClips[0]
        let retry = Task { @MainActor in await coordinator.retryUnsentClip(clip) }
        await waitUntil { coordinator.isUploading }
        coordinator.pruneUnsentClips()
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), ["clip.m4a"])
        XCTAssertEqual(coordinator.uploadingClipID, clip.id)

        retryGate.open()
        await retry.value
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
        XCTAssertNil(coordinator.uploadingClipID)
    }

    @MainActor
    func testRetryStaysProtectedWhenAnEarlierLiveActivityEndsLate() async throws {
        let store = makeSettingsStore(language: .auto)
        let failResponse = makeHTTPResponse(statusCode: 503)
        let retryGate = UploadGate()
        let transport = CoordinatorMockHTTPTransport(handlers: [
            { _ in (Data(), failResponse) },
            { _ in (Data(), failResponse) },
            { _ in
                await retryGate.wait()
                return (Data(), failResponse)
            },
        ])
        let olderClipURL = tempDir.appendingPathComponent("older.m4a")
        let recorder = CoordinatorTestRecorder(fileURL: olderClipURL)
        let liveActivity = CoordinatorTestLiveActivityManager()
        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: recorder,
            liveActivityManager: liveActivity
        )
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        let older = coordinator.unsentClips[0]

        let liveActivityGate = UploadGate()
        liveActivity.onFinishFailed = { await liveActivityGate.wait() }
        recorder.nextFileURL = tempDir.appendingPathComponent("newer.m4a")
        try await coordinator.startRecording()
        let newerUpload = Task { @MainActor in await coordinator.stopAndUpload() }
        await waitUntil { liveActivity.finishFailedCount == 2 }
        XCTAssertNil(coordinator.uploadingClipID)

        let retry = Task { @MainActor in await coordinator.retryUnsentClip(older) }
        await waitUntil { coordinator.isUploading }
        liveActivityGate.open()
        await newerUpload.value

        XCTAssertEqual(coordinator.uploadingClipID, older.id)
        coordinator.discardUnsentClip(older)
        XCTAssertTrue(FileManager.default.fileExists(atPath: olderClipURL.path))

        retryGate.open()
        await retry.value
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), ["older.m4a", "newer.m4a"])
    }

    @MainActor
    func testLaunchDeletesOnlyDictationRecordingsThatAreNotListed() async throws {
        let recordings = tempDir.appendingPathComponent("Recordings", isDirectory: true)
        try FileManager.default.createDirectory(at: recordings, withIntermediateDirectories: true)
        let listed = recordings.appendingPathComponent("dictation-listed.m4a")
        let orphan = recordings.appendingPathComponent("dictation-orphan.m4a")
        let otherFile = recordings.appendingPathComponent("notes.txt")
        let outside = tempDir.appendingPathComponent("dictation-outside.m4a")
        for file in [listed, orphan, otherFile, outside] {
            try Data([0x00]).write(to: file)
        }
        let store = SettingsStore(
            userDefaults: defaults,
            tokenStore: CoordinatorInMemoryTokenStore(token: "test-token"),
            recordingsDirectory: recordings
        )
        store.baseURLString = baseURL.absoluteString
        store.unsentClips = [UnsentClip(fileName: "dictation-listed.m4a", language: .turkish, savedAt: Date())]
        let okResponse = makeHTTPResponse(statusCode: 200)
        let transport = CoordinatorMockHTTPTransport(defaultHandler: { _ in
            (Data(#"{"text":"hello"}"#.utf8), okResponse)
        })
        let recordingURL = recordings.appendingPathComponent("dictation-recording.m4a")

        let coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: CoordinatorTestRecorder(fileURL: recordingURL),
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )

        XCTAssertFalse(FileManager.default.fileExists(atPath: orphan.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: listed.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: otherFile.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: outside.path))
        XCTAssertEqual(coordinator.unsentClips.map(\.fileName), ["dictation-listed.m4a"])

        try await coordinator.startRecording()
        coordinator.pruneUnsentClips()
        XCTAssertTrue(FileManager.default.fileExists(atPath: recordingURL.path))
        await coordinator.stopAndUpload()
        XCTAssertEqual(transport.requestCount, 1)
    }

    @MainActor
    func testLaunchKeepsRecordingsWhenTheStoredListCannotBeDecoded() throws {
        let store = makeSettingsStore(language: .auto)
        defaults.set(Data("not a clip list".utf8), forKey: "voice-for-terminal.unsentClips")
        let clipURL = tempDir.appendingPathComponent("dictation-waiting.m4a")
        try Data([0x00]).write(to: clipURL)

        let coordinator = DictationCoordinator(
            settingsStore: store,
            recorder: CoordinatorTestRecorder(fileURL: clipURL),
            liveActivityManager: CoordinatorTestLiveActivityManager()
        )

        XCTAssertTrue(coordinator.unsentClips.isEmpty)
        XCTAssertTrue(FileManager.default.fileExists(atPath: clipURL.path))
    }

    // MARK: - One Clip, one paste

    @MainActor
    func testClipThatWasNotPastedIsKeptAndSendAgainPastesItWithTheSameID() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        let okResponse = makeHTTPResponse(statusCode: 200)
        fixture.transport.setDefaultHandler { _ in
            (Data(#"{"text":"secret words","pasted":false}"#.utf8), okResponse)
        }

        try await fixture.coordinator.startRecording()
        await fixture.coordinator.stopAndUpload()

        XCTAssertEqual(fixture.coordinator.lastStatusMessage, "Not pasted: secret words")
        XCTAssertEqual(fixture.liveActivity.finishSentCount, 0)
        // The Lock Screen hides the text of a sent Dictation, but shows the message of a failed one.
        XCTAssertEqual(
            fixture.liveActivity.lastFailedMessage,
            "Not pasted. Open the app to send again."
        )
        let clip = try XCTUnwrap(fixture.coordinator.unsentClips.first)

        fixture.transport.setDefaultHandler { _ in
            (Data(#"{"text":"secret words","pasted":true}"#.utf8), okResponse)
        }
        await fixture.coordinator.retryUnsentClip(clip)

        XCTAssertEqual(fixture.coordinator.lastStatusMessage, "Sent: secret words")
        XCTAssertTrue(fixture.coordinator.unsentClips.isEmpty)
        XCTAssertEqual(
            fixture.transport.recordedRequests.map { $0.value(forHTTPHeaderField: "X-Voice-For-Terminal-Clip") },
            [clip.fileName, clip.fileName]
        )
    }

    @MainActor
    func testTheReasonOfAFailedSendSurvivesARestartWithoutTheTranscript() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        let okResponse = makeHTTPResponse(statusCode: 200)
        fixture.transport.setDefaultHandler { _ in throw DictationClientError.noAnswer }
        try await fixture.coordinator.startRecording()
        await fixture.coordinator.stopAndUpload()

        func clipAfterARestart() throws -> UnsentClip {
            let coordinator = DictationCoordinator(
                settingsStore: makeSettingsStore(language: .auto),
                recorder: CoordinatorTestRecorder(fileURL: tempDir.appendingPathComponent("unused.m4a")),
                liveActivityManager: CoordinatorTestLiveActivityManager()
            )
            return try XCTUnwrap(coordinator.unsentClips.first)
        }
        XCTAssertEqual(try clipAfterARestart().failure, DictationClientError.noAnswer.localizedDescription)

        fixture.transport.setDefaultHandler { _ in
            (Data(#"{"text":"secret words","pasted":false}"#.utf8), okResponse)
        }
        await fixture.coordinator.retryUnsentClip(try XCTUnwrap(fixture.coordinator.unsentClips.first))
        XCTAssertEqual(fixture.coordinator.unsentClips.first?.failure, "Not pasted.")
        XCTAssertEqual(try clipAfterARestart().failure, "Not pasted.")
    }

    @MainActor
    func testSendAgainForgetsTheReasonOfTheLastTryAndKeepsTheClipListed() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        let coordinator = fixture.coordinator
        fixture.transport.setDefaultHandler { _ in throw URLError(.cannotConnectToHost) }
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        let clip = try XCTUnwrap(coordinator.unsentClips.first)
        XCTAssertNotNil(clip.failure)

        let gate = UploadGate()
        fixture.transport.setDefaultHandler { _ in
            await gate.wait()
            throw DictationClientError.noAnswer
        }
        let retry = Task { @MainActor in await coordinator.retryUnsentClip(clip) }
        await waitUntil { coordinator.isUploading }
        coordinator.pruneUnsentClips()
        XCTAssertEqual(coordinator.unsentClips.map(\.id), [clip.id])
        // What a new start of the app finds when iOS closes it now.
        let stored = makeSettingsStore(language: .auto).unsentClips
        XCTAssertEqual(stored.map(\.id), [clip.id])
        XCTAssertNil(stored.first?.failure)

        gate.open()
        await retry.value
        XCTAssertEqual(
            coordinator.unsentClips.first?.failure,
            DictationClientError.noAnswer.localizedDescription
        )
    }

    @MainActor
    func testMissingAnswerAlertKeepsThePossiblePasteWarning() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        fixture.transport.setDefaultHandler { _ in throw DictationClientError.noAnswer }

        try await fixture.coordinator.startRecording()
        await fixture.coordinator.stopAndUpload()

        XCTAssertEqual(
            fixture.liveActivity.lastFailedMessage,
            "No answer in time. Check your computer before you send again."
        )
        XCTAssertTrue(fixture.liveActivity.alerted)
        let message = try XCTUnwrap(fixture.coordinator.lastStatusMessage)
        XCTAssertTrue(message.contains("Send Again does not paste it twice"), message)
        XCTAssertEqual(fixture.coordinator.unsentClips.count, 1)
    }

    @MainActor
    func testRetryHintLeavesTheLockScreenOnlyWhenNoUnsentClipIsLeft() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        let coordinator = fixture.coordinator
        fixture.transport.setDefaultHandler { _ in throw URLError(.notConnectedToInternet) }
        for name in ["first.m4a", "second.m4a"] {
            fixture.recorder.nextFileURL = tempDir.appendingPathComponent(name)
            try await coordinator.startRecording()
            await coordinator.stopAndUpload()
        }
        await coordinator.retryUnsentClip(try XCTUnwrap(coordinator.unsentClips.first))
        XCTAssertEqual(coordinator.unsentClips.count, 2)
        XCTAssertEqual(fixture.liveActivity.dismissFailedSendsCount, 0)

        let ok = makeHTTPResponse(statusCode: 200)
        fixture.transport.setDefaultHandler { _ in (Data(#"{"text":"hello"}"#.utf8), ok) }
        await coordinator.retryUnsentClip(try XCTUnwrap(coordinator.unsentClips.first))
        XCTAssertEqual(coordinator.unsentClips.count, 1)
        XCTAssertEqual(fixture.liveActivity.dismissFailedSendsCount, 0)
        coordinator.discardUnsentClip(try XCTUnwrap(coordinator.unsentClips.first))
        await waitUntil { fixture.liveActivity.dismissFailedSendsCount == 1 }
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
    }

    @MainActor
    func testSendAgainIsOfferedOnlyWhileNothingIsRecordedOrSent() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        let coordinator = fixture.coordinator
        XCTAssertTrue(coordinator.canSendAgain)

        try await coordinator.startRecording()
        XCTAssertFalse(coordinator.canSendAgain)

        let gate = UploadGate()
        fixture.transport.setDefaultHandler { _ in
            await gate.wait()
            throw URLError(.notConnectedToInternet)
        }
        let upload = Task { @MainActor in await coordinator.stopAndUpload() }
        await waitUntil { coordinator.isUploading }
        XCTAssertFalse(coordinator.canSendAgain)

        gate.open()
        await upload.value
        XCTAssertTrue(coordinator.canSendAgain)
    }

    @MainActor
    func testMissingClipDoesNotOfferSendAgain() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        try await fixture.coordinator.startRecording()
        try FileManager.default.removeItem(at: fixture.recorder.nextFileURL)
        await fixture.coordinator.stopAndUpload()
        XCTAssertTrue(fixture.coordinator.unsentClips.isEmpty)
        XCTAssertTrue(fixture.liveActivity.alerted)
        XCTAssertEqual(fixture.liveActivity.lastFailedMessage, "Not sent.")
    }

    @MainActor
    func testTheClipIsKeptUntilThePairedReceiverAnswersAgain() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        let coordinator = fixture.coordinator
        let olderReply = fixture.transport.healthReply
        let rightReply: @Sendable (URLRequest) -> Data = { healthReply(to: $0, token: "test-token") }
        fixture.transport.healthReply = rightReply
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
        XCTAssertEqual(fixture.transport.requestCount, 1)

        fixture.transport.healthReply = olderReply
        try await coordinator.startRecording()
        await coordinator.stopAndUpload()
        XCTAssertEqual(coordinator.unsentClips.count, 1)
        XCTAssertEqual(coordinator.lastStatusMessage, DictationClientError.notPairedReceiver.localizedDescription)
        XCTAssertEqual(
            fixture.liveActivity.lastFailedMessage,
            "This is not your paired Receiver. Nothing was sent."
        )

        await coordinator.retryUnsentClip(try XCTUnwrap(coordinator.unsentClips.first))
        XCTAssertEqual(coordinator.unsentClips.count, 1)
        XCTAssertEqual(fixture.transport.requestCount, 1)

        fixture.transport.healthReply = rightReply
        await coordinator.retryUnsentClip(try XCTUnwrap(coordinator.unsentClips.first))
        XCTAssertTrue(coordinator.unsentClips.isEmpty)
        XCTAssertEqual(fixture.transport.requestCount, 2)
    }

    func testLockScreenFailureSaysWhatHappenedToTheClip() {
        let notPaired = "This is not your paired Receiver. Nothing was sent."
        let notSent = ("Not sent. Open the app to send again.", "Not sent.")
        let pairAgain = ("Not sent. Pair again in the app, then send again.", "Not sent. Pair again in the app.")
        let tooLarge = "Not sent. The Clip is too large."
        let noWords = "No words recognised. Try a new Dictation."
        let expectations: [(error: Error, texts: (kept: String, gone: String))] = [
            (DictationClientError.localNetworkUnreachable(tailscalePaired: true), notSent),
            (DictationClientError.networkError("system detail"), notSent),
            (DictationClientError.uploadInterrupted, notSent),
            (DictationClientError.serverError(statusCode: 500), notSent),
            (URLError(.notConnectedToInternet), notSent),
            (DictationClientError.unauthorized, pairAgain),
            (DictationClientError.certificateMismatch, pairAgain),
            (DictationClientError.notPairedReceiver, (notPaired, notPaired)),
            (DictationClientError.recordingTooLarge(byteCount: 30_000_000), (tooLarge, tooLarge)),
            (DictationClientError.transcriptionFailed,
             ("No Transcript made. Open the app to send again.", "No Transcript made.")),
            (DictationClientError.notPasted(text: "secret words"),
             ("Not pasted. Open the app to send again.", "Not pasted.")),
            (DictationClientError.noWordsRecognised, (noWords, noWords)),
            (DictationClientError.noAnswer,
             ("No answer in time. Check your computer before you send again.",
              "No answer in time. Check your computer.")),
        ]
        for (error, texts) in expectations {
            XCTAssertEqual(DictationClientError.liveActivityMessage(for: error, kept: true), texts.kept)
            XCTAssertEqual(DictationClientError.liveActivityMessage(for: error, kept: false), texts.gone)
        }
    }

    @MainActor
    func testClipWithoutWordsIsKeptAndNotReportedAsSent() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        let okResponse = makeHTTPResponse(statusCode: 200)
        fixture.transport.setDefaultHandler { _ in (Data(#"{"text":""}"#.utf8), okResponse) }

        try await fixture.coordinator.startRecording()
        await fixture.coordinator.stopAndUpload()

        XCTAssertEqual(fixture.coordinator.lastStatusMessage, "No words recognised, nothing pasted.")
        XCTAssertEqual(fixture.liveActivity.finishSentCount, 0)
        XCTAssertEqual(fixture.liveActivity.lastFailedMessage, "No words recognised. Try a new Dictation.")
        XCTAssertEqual(fixture.coordinator.unsentClips.count, 1)
    }

    @MainActor
    func testPressDuringSendAndSendAgainExplainsWhyRecordingCannotStart() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        let coordinator = fixture.coordinator
        try await coordinator.startRecording()
        for attempt in 1...2 {
            let gate = UploadGate()
            fixture.transport.setDefaultHandler { _ in
                await gate.wait()
                throw URLError(.notConnectedToInternet)
            }
            let upload = Task { @MainActor in
                if attempt == 1 {
                    await coordinator.stopAndUpload()
                } else if let clip = coordinator.unsentClips.first {
                    await coordinator.retryUnsentClip(clip)
                }
            }
            await waitUntil { coordinator.isUploading }
            await coordinator.handleIncomingURL(try XCTUnwrap(URL(string: "voice-for-terminal://dictate")))
            XCTAssertEqual(
                coordinator.dictationErrorMessage,
                "Still sending the last Clip. Press again when it is done."
            )
            do {
                try await coordinator.toggleDictation()
                XCTFail("Expected a reason for the ignored press")
            } catch {
                XCTAssertEqual(error.localizedDescription, "Still sending the last Clip. Press again when it is done.")
                XCTAssertTrue(error is any CustomLocalizedStringResourceConvertible)
                XCTAssertEqual(fixture.liveActivity.uploadMessage, error.localizedDescription)
                XCTAssertEqual(coordinator.dictationErrorMessage, error.localizedDescription)
            }
            gate.open()
            await upload.value
            XCTAssertNil(coordinator.dictationErrorMessage)
            XCTAssertEqual(fixture.recorder.startCount, 1)
            XCTAssertEqual(fixture.transport.requestCount, attempt)
        }
    }

    @MainActor
    func testUnpairedPressExplainsFailureInAppAndOnLockScreen() async {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        fixture.settingsStore.baseURLString = ""
        do {
            try await fixture.coordinator.toggleDictation()
            XCTFail("Expected a Pairing error")
        } catch {
            XCTAssertTrue(error is any CustomLocalizedStringResourceConvertible)
            XCTAssertEqual(fixture.liveActivity.lastFailedMessage, error.localizedDescription)
            XCTAssertEqual(fixture.coordinator.dictationErrorMessage, DictationCoordinator.inAppNotConfiguredMessage)
        }
        XCTAssertEqual(fixture.recorder.startCount, 0)
    }

    @MainActor
    func testLockedKeychainRequestsUnlockInsteadOfPairing() async {
        struct LockedStore: TokenStoring {
            func loadToken() throws -> String? { throw KeychainError.unhandledStatus(errSecInteractionNotAllowed) }
            func saveToken(_ token: String) throws { XCTFail("Unexpected save") }
        }
        let activity = CoordinatorTestLiveActivityManager()
        let store = SettingsStore(userDefaults: defaults, tokenStore: LockedStore(), recordingsDirectory: tempDir)
        let coordinator = DictationCoordinator(settingsStore: store, liveActivityManager: activity)
        do {
            try await coordinator.toggleDictation()
            XCTFail("Expected an unlock prompt")
        } catch {
            XCTAssertEqual(error.localizedDescription, "Unlock your iPhone once, then try again.")
            XCTAssertEqual(activity.lastFailedMessage, error.localizedDescription)
            XCTAssertEqual(coordinator.dictationErrorMessage, error.localizedDescription)
        }
        XCTAssertEqual(activity.startListeningCount, 0)
    }

    @MainActor
    func testDisabledActivitiesKeepTheReasonWithoutStartingAnActivity() async {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        fixture.liveActivity.areActivitiesEnabled = false
        do {
            try await fixture.coordinator.toggleDictation()
            XCTFail("Expected a Live Activities error")
        } catch {
            XCTAssertEqual(error as? VoiceForTerminalError, .liveActivitiesDisabled)
            XCTAssertEqual(fixture.coordinator.dictationErrorMessage, error.localizedDescription)
        }
        XCTAssertEqual(fixture.liveActivity.finishFailedCount, 0)
        XCTAssertEqual(fixture.recorder.startCount, 0)
    }

    @MainActor
    func testBusyMicrophoneExplainsHowToTryAgain() async {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        fixture.recorder.startError = NSError(
            domain: NSOSStatusErrorDomain,
            code: Int(AVAudioSession.ErrorCode.insufficientPriority.rawValue)
        )
        let message = "Another app or a call is using the microphone. Try again afterwards."
        do {
            try await fixture.coordinator.toggleDictation()
            XCTFail("Expected a busy microphone")
        } catch {
            XCTAssertEqual(error.localizedDescription, message)
            XCTAssertEqual(fixture.liveActivity.lastFailedMessage, message)
            XCTAssertEqual(fixture.coordinator.dictationErrorMessage, message)
        }
    }

    @MainActor
    func testBackgroundRefusalPointsToTheAppOnlyWhenTheStartCameFromOutsideIt() async {
        for code in [AVAudioSession.ErrorCode.cannotInterruptOthers, .cannotStartRecording] {
            for fromIntent in [true, false] {
                let fixture = makeFixture(initialIdleTimerDisabled: false)
                fixture.recorder.startError = NSError(domain: NSOSStatusErrorDomain, code: Int(code.rawValue))
                if fromIntent {
                    try? await fixture.coordinator.toggleDictation()
                } else {
                    await fixture.coordinator.startDictationFromApp()
                }
                XCTAssertEqual(
                    fixture.coordinator.dictationErrorMessage,
                    fromIntent
                        ? "iOS did not allow the microphone from the Lock Screen. Open the app and start there."
                        : "Unable to start microphone recording. End calls, close other apps that use the microphone and try again."
                )
                XCTAssertEqual(
                    fixture.coordinator.microphoneStartErrorCode?.hasPrefix("AVAudioSession \(code.rawValue) "),
                    true
                )
                XCTAssertEqual(fixture.liveActivity.lastFailedMessage, fixture.coordinator.dictationErrorMessage)
                XCTAssertEqual(fixture.liveActivity.finishFailedCount, 1)
            }
        }
    }

    @MainActor
    func testARecorderThatDoesNotStartAlsoHasACode() async {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        fixture.recorder.startError = AudioRecorderError.failedToStart
        await fixture.coordinator.startDictationFromApp()
        XCTAssertEqual(fixture.coordinator.dictationErrorMessage, "Unable to start microphone recording. End calls, close other apps that use the microphone and try again.")
        XCTAssertEqual(fixture.coordinator.microphoneStartErrorCode?.hasPrefix("AVAudioRecorder app-"), true)
    }

    @MainActor
    func testCallerSelectsSessionSettingsAndKeepsClipQuality() async throws {
        for caller in ["intent", "app", "link", "offline"] {
            let session = RecordingTestSession()
            let capture = RecordingTestCapture()
            var settings: [String: Any] = [:]
            let recorder = AudioRecorder(recordingsDirectory: tempDir, session: session, makeRecorder: { _, requested in
                settings = requested
                return capture
            })
            defer { recorder.cancelRecording() }
            if caller == "offline" {
                let controller = OfflineMicTestController(
                    recorder: recorder,
                    player: ScenePhaseTestAudioPlayer(),
                    requestPermission: { true },
                    clipsDirectory: tempDir,
                    observeAudioInterruptions: false
                )
                await controller.startRecording()
                XCTAssertTrue(controller.isRecording)
            } else {
                let coordinator = DictationCoordinator(
                    settingsStore: makeSettingsStore(language: .auto),
                    recorder: recorder,
                    liveActivityManager: CoordinatorTestLiveActivityManager(),
                    isMicrophonePermissionGranted: { true },
                    requestMicrophonePermission: { true },
                    observeAudioInterruptions: false,
                    idleTimerController: CoordinatorTestIdleTimerController()
                )
                if caller == "intent" {
                    try await coordinator.toggleDictation()
                } else if caller == "link" {
                    await coordinator.handleIncomingURL(URL(string: "voice-for-terminal://dictate")!)
                } else {
                    await coordinator.toggleDictationFromApp()
                }
                XCTAssertTrue(coordinator.isRecording, caller)
            }
            XCTAssertEqual(session.categories, [caller == "intent" ? .playAndRecord : .record], caller)
            XCTAssertEqual(session.modes, [.default], caller)
            XCTAssertEqual(session.categoryOptions, [caller == "intent" ? [.mixWithOthers, .allowBluetoothA2DP] : []], caller)
            XCTAssertEqual(session.activations, [true], caller)
            XCTAssertEqual(session.activationOptions, [[]], caller)
            XCTAssertEqual(capture.startCount, 1, caller)
            XCTAssertTrue(capture.isMeteringEnabled, caller)
            XCTAssertEqual(settings as NSDictionary, AudioRecorder.recordingSettings as NSDictionary, caller)
            XCTAssertEqual(settings[AVFormatIDKey] as? Int, Int(kAudioFormatMPEG4AAC))
            XCTAssertEqual(settings[AVSampleRateKey] as? Int, 16_000)
            XCTAssertEqual(settings[AVNumberOfChannelsKey] as? Int, 1)
            XCTAssertEqual(settings[AVEncoderAudioQualityKey] as? Int, AVAudioQuality.high.rawValue)
            XCTAssertEqual(settings[AVEncoderBitRateKey] as? Int, 32_000)
        }
    }

    @MainActor
    func testRefusedIntentStartDeactivatesBeforeReportingAndDoesNotRetry() async {
        let session = RecordingTestSession()
        session.failure = .activation
        let capture = RecordingTestCapture()
        let recorder = AudioRecorder(recordingsDirectory: tempDir, session: session, makeRecorder: { _, _ in capture })
        defer { recorder.cancelRecording() }
        let activity = CoordinatorTestLiveActivityManager()
        let coordinator = DictationCoordinator(
            settingsStore: makeSettingsStore(language: .auto),
            recorder: recorder,
            liveActivityManager: activity,
            isMicrophonePermissionGranted: { true },
            observeAudioInterruptions: false,
            idleTimerController: CoordinatorTestIdleTimerController()
        )
        activity.onFinishFailed = {
            XCTAssertEqual(session.activations.last, false)
        }
        do {
            try await coordinator.toggleDictation()
            XCTFail("Expected the activation to fail")
        } catch {
            XCTAssertEqual(error.localizedDescription,
                           "iOS did not allow the microphone from the Lock Screen. Open the app and start there.")
        }
        XCTAssertFalse(coordinator.isRecording)
        XCTAssertEqual(session.activations.filter { $0 }.count, 1)
        XCTAssertEqual(capture.startCount, 0)
        XCTAssertEqual(coordinator.microphoneStartErrorCode?.hasPrefix("AVAudioSession 560557684 control-"), true)
        XCTAssertFalse(activity.lastFailedMessage?.contains("560557684") ?? true)
    }

    @MainActor
    func testMicrophoneStartCodeIsKeptOnlyForTheAppsCurrentStartError() async throws {
        for fromIntent in [true, false] {
            for code in [AVAudioSession.ErrorCode.cannotInterruptOthers, .insufficientPriority, .isBusy] {
                let fixture = makeFixture(initialIdleTimerDisabled: false)
                fixture.recorder.startError = NSError(domain: NSOSStatusErrorDomain, code: Int(code.rawValue))
                if fromIntent {
                    do {
                        try await fixture.coordinator.toggleDictation()
                        XCTFail("Expected microphone start failure")
                    } catch {
                        XCTAssertFalse(error.localizedDescription.contains("Code:"))
                    }
                } else {
                    await fixture.coordinator.startDictationFromApp()
                }
                XCTAssertEqual(fixture.coordinator.microphoneStartErrorCode?.hasPrefix("AVAudioSession \(code.rawValue) "), true)
                XCTAssertFalse(fixture.liveActivity.lastFailedMessage?.contains("Code:") ?? true)
                XCTAssertFalse(fixture.liveActivity.lastFailedMessage?.contains(String(code.rawValue)) ?? true)
                XCTAssertEqual(fixture.recorder.startCount, 1)
                XCTAssertEqual(fixture.recorder.cancelCount, 1)
                XCTAssertFalse(fixture.coordinator.isRecording)

                fixture.settingsStore.baseURLString = ""
                await fixture.coordinator.startDictationFromApp()
                XCTAssertEqual(fixture.coordinator.dictationErrorMessage, DictationCoordinator.inAppNotConfiguredMessage)
                XCTAssertNil(fixture.coordinator.microphoneStartErrorCode)

                fixture.settingsStore.baseURLString = baseURL.absoluteString
                fixture.recorder.startError = nil
                await fixture.coordinator.startDictationFromApp()
                XCTAssertTrue(fixture.coordinator.isRecording)
                XCTAssertNil(fixture.coordinator.dictationErrorMessage)
                XCTAssertNil(fixture.coordinator.microphoneStartErrorCode)
                await fixture.coordinator.stopAndUpload()
            }
        }
    }

    @MainActor
    func testRecorderStoppingOnItsOwnKeepsTheClipWhenSendingFails() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        fixture.transport.setDefaultHandler { _ in throw URLError(.notConnectedToInternet) }
        try await fixture.coordinator.startRecording()
        fixture.recorder.emitAutoStop(.interrupted)
        await waitUntil { fixture.liveActivity.finishFailedCount == 1 }
        XCTAssertEqual(fixture.transport.requestCount, 1)
        XCTAssertEqual(fixture.coordinator.unsentClips.count, 1)
        XCTAssertTrue(fixture.coordinator.lastStatusMessage?.hasPrefix("Interrupted. ") == true)
        XCTAssertFalse(fixture.coordinator.isRecording)
    }

    @MainActor
    func testFiveMinuteLimitIsExplainedWhenTheClipIsSent() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        try await fixture.coordinator.startRecording()
        fixture.recorder.emitAutoStop(.maxDurationReached)
        await waitUntil { fixture.liveActivity.finishSentCount == 1 }
        let message = "Stopped after 5 minutes, sent what was recorded."
        XCTAssertEqual(fixture.coordinator.lastStatusMessage, "\(message) hello world")
        XCTAssertEqual(fixture.liveActivity.lastSentPreview, message)
        let phase = try XCTUnwrap(fixture.liveActivity.lastSentState?.phase)
        XCTAssertEqual(LiveActivityManager.visibleTime(for: phase), 15 * 60)
        XCTAssertFalse(fixture.liveActivity.alerted)
    }

    @MainActor
    func testFiveMinuteLimitIsExplainedInTheAppWhenSendingFails() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        fixture.transport.setDefaultHandler { _ in throw URLError(.notConnectedToInternet) }
        try await fixture.coordinator.startRecording()
        fixture.recorder.emitAutoStop(.maxDurationReached)
        await waitUntil { fixture.liveActivity.finishFailedCount == 1 }
        XCTAssertTrue(fixture.coordinator.lastStatusMessage?.hasPrefix("Stopped after 5 minutes. ") == true)
        XCTAssertEqual(fixture.liveActivity.lastFailedMessage, "Not sent. Open the app to send again.")
        XCTAssertEqual(fixture.coordinator.unsentClips.count, 1)
    }

    @MainActor
    func testMediaServicesResetSendsThePartialClipOnce() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        try await fixture.coordinator.startRecording()
        fixture.notificationCenter.post(name: AVAudioSession.mediaServicesWereResetNotification, object: nil)
        await waitUntil { fixture.liveActivity.finishSentCount == 1 }
        XCTAssertFalse(fixture.coordinator.isRecording)
        XCTAssertEqual(fixture.transport.requestCount, 1)
        XCTAssertEqual(fixture.coordinator.lastStatusMessage, "Interrupted, sent what was recorded. hello world")
        XCTAssertEqual(fixture.liveActivity.lastSentState?.phase, .interrupted)
        XCTAssertEqual(fixture.liveActivity.lastSentPreview, "Sent what was recorded.")
    }

    @MainActor
    func testStaleActivityReplacesOnlyRunningPhasesWithInterrupted() throws {
        let start = Date()
        let upload = start.addingTimeInterval(300)
        let listening = LiveActivityManager.content(for: .listening(startedAt: start), now: start)
        let sending = LiveActivityManager.content(for: .uploading(startedAt: start), now: upload)
        XCTAssertGreaterThan(try XCTUnwrap(listening.staleDate), start.addingTimeInterval(300))
        XCTAssertGreaterThan(try XCTUnwrap(sending.staleDate), upload.addingTimeInterval(614))
        for state in [listening.state, sending.state] {
            XCTAssertEqual(state.displayed(isStale: false), state)
            XCTAssertEqual(state.displayed(isStale: true).phase, .interrupted)
            XCTAssertNil(state.displayed(isStale: true).detail)
        }
        let sent = DictationActivityAttributes.ContentState.sent(startedAt: start, preview: "hello")
        XCTAssertEqual(sent.displayed(isStale: true), sent)
        XCTAssertNil(LiveActivityManager.content(for: sent).staleDate)
        // A new Dictation can start while the result of the last one is still in the Dynamic Island.
        XCTAssertGreaterThan(listening.relevanceScore, LiveActivityManager.content(for: sent).relevanceScore)
    }

    @MainActor
    func testTwoPressesAtOnceStartOneDictationAndTheNextOneSendsIt() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        let coordinator = fixture.coordinator
        let gate = UploadGate()
        fixture.liveActivity.onStartListening = { await gate.wait() }
        let first = Task { @MainActor in try await coordinator.toggleDictation() }
        await waitUntil { fixture.liveActivity.startListeningCount == 1 }
        try await coordinator.toggleDictation()
        gate.open()
        try await first.value
        XCTAssertTrue(coordinator.isRecording)
        XCTAssertEqual(fixture.liveActivity.startListeningCount, 1)
        XCTAssertEqual(fixture.recorder.startCount, 1)

        try await coordinator.toggleDictation()
        XCTAssertFalse(coordinator.isRecording)
        XCTAssertEqual(fixture.recorder.startCount, 1)
        XCTAssertEqual(fixture.transport.requestCount, 1)
    }

    func testStopButtonShowsOnlyWhileRecording() {
        let now = Date()
        let recording = DictationActivityAttributes.ContentState.listening(startedAt: now)
        XCTAssertTrue(recording.showsStopButton)
        XCTAssertFalse(recording.displayed(isStale: true).showsStopButton)
        for state in [
            DictationActivityAttributes.ContentState.uploading(startedAt: now),
            .sent(startedAt: now, preview: "hello"),
            .failed(startedAt: now, message: "Not sent."),
            .init(phase: .interrupted, startedAt: now, detail: nil),
        ] {
            XCTAssertFalse(state.showsStopButton, state.phase.rawValue)
        }
    }

    func testATapOnTheLiveActivityFitsEveryState() {
        let now = Date()
        let states: [(DictationActivityAttributes.ContentState, DictationActivityAttributes.ContentState.Tap)] = [
            (.listening(startedAt: now), .stop),
            (.uploading(startedAt: now), .nothing),
            (.sent(startedAt: now, preview: "hello"), .dismiss),
            (.failed(startedAt: now, message: "Not sent."), .openApp),
            (.init(phase: .interrupted, startedAt: now, detail: nil), .openApp),
        ]
        for (state, tap) in states {
            XCTAssertEqual(state.tap, tap, state.phase.rawValue)
            XCTAssertEqual(state.showsStopButton, tap == .stop, state.phase.rawValue)
        }
        // After the app closed while it recorded or sent, there is something to look at in the app.
        XCTAssertEqual(DictationActivityAttributes.ContentState.listening(startedAt: now).displayed(isStale: true).tap, .openApp)
        XCTAssertEqual(DictationActivityAttributes.ContentState.uploading(startedAt: now).displayed(isStale: true).tap, .openApp)
    }

    func testTheButtonsOfTheLiveActivityAskForNoAuthenticationAndDoNotOpenTheApp() {
        XCTAssertEqual(StopDictationIntent.authenticationPolicy, .alwaysAllowed)
        XCTAssertEqual(DismissSentDictationIntent.authenticationPolicy, .alwaysAllowed)
        XCTAssertFalse(StopDictationIntent.openAppWhenRun)
        XCTAssertFalse(DismissSentDictationIntent.openAppWhenRun)
    }

    @MainActor
    func testATapWhileSendingOrAfterwardsOnlyTakesTheResultAway() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        let coordinator = fixture.coordinator
        let gate = UploadGate()
        let response = makeHTTPResponse(statusCode: 200)
        fixture.transport.setDefaultHandler { _ in
            await gate.wait()
            return (Data(#"{"text":"hello world"}"#.utf8), response)
        }
        try await coordinator.toggleDictation()
        // Two fast taps: the banner shows Sending already when the second one arrives.
        let stop = Task { @MainActor in await StopDictationIntent().stop(coordinator) }
        await waitUntil { fixture.transport.requestCount == 1 }
        await DismissSentDictationIntent().dismiss(coordinator)
        XCTAssertTrue(coordinator.isUploading)
        XCTAssertNil(coordinator.dictationErrorMessage)
        XCTAssertNil(fixture.liveActivity.uploadMessage)

        gate.open()
        await stop.value
        await DismissSentDictationIntent().dismiss(coordinator)
        XCTAssertEqual(fixture.liveActivity.dismissSentCount, 2)
        XCTAssertFalse(coordinator.isRecording)
        XCTAssertEqual(fixture.recorder.startCount, 1)
        XCTAssertEqual(fixture.recorder.stopCount, 1)
        XCTAssertEqual(fixture.transport.requestCount, 1)
        XCTAssertEqual(coordinator.lastStatusMessage, "Sent: hello world")
    }

    @MainActor
    func testStopIntentStopsAndSendsOnceAndNeverStartsADictation() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        let coordinator = fixture.coordinator
        let gate = UploadGate()
        let response = makeHTTPResponse(statusCode: 200)
        fixture.transport.setDefaultHandler { _ in
            await gate.wait()
            return (Data(#"{"text":"hello world"}"#.utf8), response)
        }

        // Nothing is recording, as after the app was closed.
        await StopDictationIntent().stop(coordinator)
        XCTAssertEqual(fixture.recorder.startCount, 0)
        XCTAssertEqual(fixture.recorder.stopCount, 0)
        XCTAssertEqual(fixture.liveActivity.startListeningCount, 0)

        try await coordinator.toggleDictation()
        let taps = (0..<2).map { _ in
            Task { @MainActor in await StopDictationIntent().stop(coordinator) }
        }
        await waitUntil { fixture.transport.requestCount == 1 }
        XCTAssertTrue(coordinator.isUploading)

        // A tap during sending changes nothing.
        await StopDictationIntent().stop(coordinator)
        XCTAssertTrue(coordinator.isUploading)
        XCTAssertNil(fixture.liveActivity.uploadMessage)
        XCTAssertNil(coordinator.dictationErrorMessage)

        gate.open()
        for tap in taps { await tap.value }
        await StopDictationIntent().stop(coordinator)
        XCTAssertFalse(coordinator.isRecording)
        XCTAssertEqual(fixture.recorder.startCount, 1)
        XCTAssertEqual(fixture.recorder.stopCount, 1)
        XCTAssertEqual(fixture.transport.requestCount, 1)
        XCTAssertEqual(fixture.liveActivity.finishSentCount, 1)
    }

    @MainActor
    func testAResultStaysInTheDynamicIslandForAFewSecondsWhileThereIsTime() {
        func pause(isInBackground: Bool = true, backgroundTime: TimeInterval) -> TimeInterval {
            LiveActivityManager.resultPause(isInBackground: isInBackground, backgroundTime: backgroundTime)
        }
        XCTAssertEqual(pause(backgroundTime: 25), 4)
        XCTAssertEqual(pause(backgroundTime: .greatestFiniteMagnitude), 4)
        // The activity has to end before iOS stops the app.
        XCTAssertEqual(pause(backgroundTime: 7), 2)
        XCTAssertEqual(pause(backgroundTime: 3), 0)
        XCTAssertEqual(pause(isInBackground: false, backgroundTime: .greatestFiniteMagnitude), 0)
    }

    @MainActor
    func testTheResultIsShownAndPausesBeforeTheActivityEnds() async {
        var steps: [String] = []
        var shownAt = ContinuousClock.now
        var shownFor = Duration.zero
        await LiveActivityManager.showResult {
            steps.append("update")
            shownAt = .now
        } pause: {
            steps.append("pause")
            return 0.2
        } end: {
            steps.append("end")
            shownFor = shownAt.duration(to: .now)
        }
        XCTAssertEqual(steps, ["update", "pause", "end"])
        XCTAssertGreaterThanOrEqual(shownFor, .milliseconds(200))
    }

    @MainActor
    func testInterruptedResultStaysVisibleAfterACall() {
        XCTAssertEqual(LiveActivityManager.visibleTime(for: .interrupted), 15 * 60)
        XCTAssertEqual(LiveActivityManager.visibleTime(for: .failed, alert: true), 15 * 60)
        XCTAssertEqual(LiveActivityManager.visibleTime(for: .failed), 15)
        XCTAssertEqual(LiveActivityManager.visibleTime(for: .sent), 4)
    }

    // MARK: - Idle timer & recording lifecycle

    @MainActor
    func testIdleTimerDisabledWhileRecordingAndRestoredOnManualStop() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)

        try await fixture.coordinator.toggleDictation()
        XCTAssertTrue(fixture.coordinator.isRecording)
        XCTAssertTrue(fixture.idleTimer.isIdleTimerDisabled)

        try await fixture.coordinator.toggleDictation()
        XCTAssertFalse(fixture.coordinator.isRecording)
        XCTAssertFalse(fixture.idleTimer.isIdleTimerDisabled)
        XCTAssertEqual(fixture.idleTimer.assignedValues, [true, false])
        XCTAssertEqual(fixture.liveActivity.finishSentCount, 1)
        XCTAssertEqual(fixture.transport.requestCount, 1)
    }

    @MainActor
    func testIdleTimerRestoresPreviousTrueValueWhenRecordingEnds() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: true)

        try await fixture.coordinator.startRecording()
        XCTAssertTrue(fixture.coordinator.isRecording)
        XCTAssertTrue(fixture.idleTimer.isIdleTimerDisabled)

        await fixture.coordinator.stopAndUpload()
        XCTAssertFalse(fixture.coordinator.isRecording)
        XCTAssertTrue(fixture.idleTimer.isIdleTimerDisabled)
        XCTAssertEqual(fixture.idleTimer.assignedValues, [true, true])
    }

    @MainActor
    func testIdleTimerRestoredOnSilenceAutoStop() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)

        try await fixture.coordinator.startRecording()
        XCTAssertTrue(fixture.idleTimer.isIdleTimerDisabled)

        fixture.recorder.emitAutoStop(.silenceAfterSpeech)
        await waitUntil { fixture.liveActivity.finishSentCount == 1 }

        XCTAssertFalse(fixture.coordinator.isRecording)
        XCTAssertFalse(fixture.idleTimer.isIdleTimerDisabled)
        XCTAssertEqual(fixture.transport.requestCount, 1)
        XCTAssertEqual(fixture.liveActivity.lastSentPreview, "hello world")
    }

    @MainActor
    func testIdleTimerRestoredOnMaxDurationAutoStop() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)

        try await fixture.coordinator.startRecording()
        XCTAssertTrue(fixture.idleTimer.isIdleTimerDisabled)

        fixture.recorder.emitAutoStop(.maxDurationReached)
        await waitUntil { fixture.liveActivity.finishSentCount == 1 }

        XCTAssertFalse(fixture.coordinator.isRecording)
        XCTAssertFalse(fixture.idleTimer.isIdleTimerDisabled)
        XCTAssertEqual(fixture.transport.requestCount, 1)
    }

    @MainActor
    func testIdleTimerRestoredOnNoSpeechDiscard() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)

        try await fixture.coordinator.startRecording()
        XCTAssertTrue(fixture.idleTimer.isIdleTimerDisabled)

        fixture.recorder.emitAutoStop(.noSpeechTimeout)
        await waitUntil { fixture.liveActivity.finishFailedCount == 1 }

        XCTAssertFalse(fixture.coordinator.isRecording)
        XCTAssertFalse(fixture.idleTimer.isIdleTimerDisabled)
        XCTAssertEqual(fixture.recorder.cancelCount, 1)
        XCTAssertEqual(fixture.transport.requestCount, 0)
        XCTAssertFalse(fixture.liveActivity.alerted)
        XCTAssertEqual(fixture.liveActivity.lastFailedMessage, "No speech detected.")
        XCTAssertEqual(fixture.coordinator.lastStatusMessage, "No speech detected.")
    }

    @MainActor
    func testIdleTimerRestoredOnErrors() async throws {
        // 1. Live Activity fails to start.
        let activityFail = makeFixture(initialIdleTimerDisabled: false)
        activityFail.liveActivity.startError = VoiceForTerminalError.liveActivitiesDisabled
        do {
            try await activityFail.coordinator.startRecording()
            XCTFail("Expected startRecording to throw")
        } catch let error as VoiceForTerminalError {
            XCTAssertEqual(error, .liveActivitiesDisabled)
        }
        XCTAssertFalse(activityFail.coordinator.isRecording)
        XCTAssertFalse(activityFail.idleTimer.isIdleTimerDisabled)
        XCTAssertEqual(activityFail.recorder.startCount, 0)

        // 2. Recorder fails to start.
        let startFail = makeFixture(initialIdleTimerDisabled: false)
        startFail.recorder.startError = AudioRecorderError.failedToStart
        do {
            try await startFail.coordinator.startRecording()
            XCTFail("Expected startRecording to throw")
        } catch let error as AudioRecorderError {
            XCTAssertEqual(error, .didNotStartOutsideApp)
        }
        XCTAssertFalse(startFail.coordinator.isRecording)
        XCTAssertFalse(startFail.idleTimer.isIdleTimerDisabled)
        XCTAssertEqual(startFail.liveActivity.finishFailedCount, 1)

        // 3. Recorder returns nil on stop.
        let stopNil = makeFixture(initialIdleTimerDisabled: false)
        stopNil.recorder.returnNilOnStop = true
        try await stopNil.coordinator.startRecording()
        XCTAssertTrue(stopNil.idleTimer.isIdleTimerDisabled)
        await stopNil.coordinator.stopAndUpload()
        XCTAssertFalse(stopNil.coordinator.isRecording)
        XCTAssertFalse(stopNil.idleTimer.isIdleTimerDisabled)
        XCTAssertEqual(stopNil.liveActivity.endImmediatelyCount, 1)

        // 4. Upload fails after recording stops.
        let uploadFail = makeFixture(initialIdleTimerDisabled: false)
        uploadFail.transport.setDefaultHandler { request in
            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 503,
                httpVersion: "HTTP/1.1",
                headerFields: nil
            )!
            return (Data(), response)
        }
        try await uploadFail.coordinator.startRecording()
        XCTAssertTrue(uploadFail.idleTimer.isIdleTimerDisabled)
        await uploadFail.coordinator.stopAndUpload()
        XCTAssertFalse(uploadFail.coordinator.isRecording)
        XCTAssertFalse(uploadFail.idleTimer.isIdleTimerDisabled)
        XCTAssertFalse(uploadFail.coordinator.unsentClips.isEmpty)
        XCTAssertEqual(uploadFail.liveActivity.finishFailedCount, 1)
    }

    @MainActor
    func testIdleTimerRestoredOnTaskCancellation() async throws {
        let taskCancel = makeFixture(initialIdleTimerDisabled: false)
        let taskBox = StartTaskBox()
        taskCancel.liveActivity.onStartListening = {
            taskBox.task?.cancel()
        }
        taskBox.task = Task { @MainActor in
            try await taskCancel.coordinator.startRecording()
        }
        do {
            try await taskBox.task!.value
            XCTFail("Expected CancellationError")
        } catch is CancellationError {
            // expected
        }
        XCTAssertFalse(taskCancel.coordinator.isRecording)
        XCTAssertFalse(taskCancel.idleTimer.isIdleTimerDisabled)
        XCTAssertEqual(taskCancel.recorder.startCount, 0)
        XCTAssertEqual(taskCancel.liveActivity.endImmediatelyCount, 1)
    }

    @MainActor
    func testIdleTimerRestoredOnAudioSessionInterruption() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)

        try await fixture.coordinator.startRecording()
        XCTAssertTrue(fixture.idleTimer.isIdleTimerDisabled)

        fixture.notificationCenter.post(
            name: AVAudioSession.interruptionNotification,
            object: AVAudioSession.sharedInstance(),
            userInfo: [
                AVAudioSessionInterruptionTypeKey: AVAudioSession.InterruptionType.began.rawValue,
            ]
        )
        await waitUntil { fixture.liveActivity.finishSentCount == 1 }

        XCTAssertFalse(fixture.coordinator.isRecording)
        XCTAssertFalse(fixture.idleTimer.isIdleTimerDisabled)
        XCTAssertEqual(fixture.coordinator.lastStatusMessage, "Interrupted, sent what was recorded. hello world")
        XCTAssertEqual(fixture.liveActivity.lastSentState?.phase, .interrupted)
        XCTAssertEqual(fixture.liveActivity.lastSentPreview, "Sent what was recorded.")
        XCTAssertEqual(fixture.transport.requestCount, 1)
    }

    @MainActor
    func testInactiveAndBackgroundTransitionsDoNotStopActiveRecording() async throws {
        let fixture = makeFixture(initialIdleTimerDisabled: false)
        let micTestDir = tempDir.appendingPathComponent("mictest", isDirectory: true)
        try FileManager.default.createDirectory(at: micTestDir, withIntermediateDirectories: true)
        let micTestRecorder = ScenePhaseTestMicRecorder(fileURL: micTestDir.appendingPathComponent("mic.m4a"))
        let micTest = OfflineMicTestController(
            recorder: micTestRecorder,
            player: ScenePhaseTestAudioPlayer(),
            requestPermission: { true },
            clipsDirectory: micTestDir,
            observeAudioInterruptions: false
        )

        try await fixture.coordinator.startRecording()
        XCTAssertTrue(fixture.coordinator.isRecording)
        XCTAssertTrue(fixture.idleTimer.isIdleTimerDisabled)

        // Simulate foreground -> inactive -> background scene transitions and UIKit notifications.
        var permissionRefreshes = 0
        SettingsView.handleScenePhaseChange(
            .inactive,
            isDictationRecording: fixture.coordinator.isRecording,
            micTest: micTest,
            refreshPermissions: { permissionRefreshes += 1 }
        )
        fixture.notificationCenter.post(name: UIApplication.willResignActiveNotification, object: nil)

        XCTAssertTrue(fixture.coordinator.isRecording)
        XCTAssertEqual(fixture.recorder.stopCount, 0)
        XCTAssertEqual(fixture.recorder.cancelCount, 0)
        XCTAssertTrue(fixture.idleTimer.isIdleTimerDisabled)

        // Even if the mic test happened to be active, backgrounding during active dictation
        // must not deactivate the shared AVAudioSession.
        await micTest.startRecording()
        XCTAssertTrue(micTest.isRecording)

        SettingsView.handleScenePhaseChange(
            .background,
            isDictationRecording: fixture.coordinator.isRecording,
            micTest: micTest,
            refreshPermissions: { permissionRefreshes += 1 }
        )
        fixture.notificationCenter.post(name: UIApplication.didEnterBackgroundNotification, object: nil)

        XCTAssertTrue(fixture.coordinator.isRecording)
        XCTAssertEqual(fixture.recorder.stopCount, 0)
        XCTAssertEqual(fixture.recorder.cancelCount, 0)
        XCTAssertTrue(fixture.idleTimer.isIdleTimerDisabled)
        XCTAssertFalse(micTest.isRecording)
        XCTAssertEqual(micTestRecorder.lastDeactivateSession, false)
        XCTAssertEqual(permissionRefreshes, 0)

        // Recording continues in the background and finishes normally on silence auto-stop.
        fixture.recorder.emitAutoStop(.silenceAfterSpeech)
        await waitUntil { fixture.liveActivity.finishSentCount == 1 }

        XCTAssertFalse(fixture.coordinator.isRecording)
        XCTAssertFalse(fixture.idleTimer.isIdleTimerDisabled)
        XCTAssertEqual(fixture.transport.requestCount, 1)
        XCTAssertEqual(fixture.liveActivity.finishSentCount, 1)

        // When dictation is not recording, backgrounding still stops mic test and deactivates the session.
        await micTest.startRecording()
        SettingsView.handleScenePhaseChange(
            .background,
            isDictationRecording: fixture.coordinator.isRecording,
            micTest: micTest,
            refreshPermissions: { permissionRefreshes += 1 }
        )
        XCTAssertFalse(micTest.isRecording)
        XCTAssertEqual(micTestRecorder.lastDeactivateSession, true)

        SettingsView.handleScenePhaseChange(
            .active,
            isDictationRecording: fixture.coordinator.isRecording,
            micTest: micTest,
            refreshPermissions: { permissionRefreshes += 1 }
        )
        XCTAssertEqual(permissionRefreshes, 1)
    }

    @MainActor
    func testOnlyDeniedMicrophoneAccessLinksToAppSettings() {
        XCTAssertEqual(SettingsView.microphoneSettingsURL(for: .denied)?.absoluteString, UIApplication.openSettingsURLString)
        XCTAssertNil(SettingsView.microphoneSettingsURL(for: .undetermined))
        XCTAssertNil(SettingsView.microphoneSettingsURL(for: .granted))
    }

    @MainActor
    func testApplicationIdleTimerControllerSyncsWithUIApplication() {
        let original = UIApplication.shared.isIdleTimerDisabled
        defer { UIApplication.shared.isIdleTimerDisabled = original }

        let controller = ApplicationIdleTimerController()
        controller.isIdleTimerDisabled = true
        XCTAssertTrue(UIApplication.shared.isIdleTimerDisabled)

        controller.isIdleTimerDisabled = false
        XCTAssertFalse(UIApplication.shared.isIdleTimerDisabled)
    }

    @MainActor
    func testScreenStaysAwakeUntilTheLastOfTwoRecordingsEnds() {
        let original = UIApplication.shared.isIdleTimerDisabled
        defer { UIApplication.shared.isIdleTimerDisabled = original }

        let micTest = ApplicationIdleTimerController()
        let dictation = ApplicationIdleTimerController()
        micTest.isIdleTimerDisabled = true

        // A Dictation starts during the mic test, which stops right after.
        let savedByDictation = dictation.isIdleTimerDisabled
        XCTAssertFalse(savedByDictation)
        dictation.isIdleTimerDisabled = true
        micTest.isIdleTimerDisabled = false
        XCTAssertTrue(UIApplication.shared.isIdleTimerDisabled)

        dictation.isIdleTimerDisabled = savedByDictation
        XCTAssertFalse(UIApplication.shared.isIdleTimerDisabled)
    }

    // MARK: - Helpers

    private struct TestFixture {
        let coordinator: DictationCoordinator
        let settingsStore: SettingsStore
        let recorder: CoordinatorTestRecorder
        let liveActivity: CoordinatorTestLiveActivityManager
        let idleTimer: CoordinatorTestIdleTimerController
        let transport: CoordinatorMockHTTPTransport
        let notificationCenter: NotificationCenter
    }

    @MainActor
    private func makeFixture(
        initialIdleTimerDisabled: Bool,
        language: DictationLanguage = .auto
    ) -> TestFixture {
        let settingsStore = makeSettingsStore(language: language)
        let okResponse = makeHTTPResponse(statusCode: 200)
        let transport = CoordinatorMockHTTPTransport(defaultHandler: { _ in
            (Data(#"{"text":"hello world"}"#.utf8), okResponse)
        })
        let client = DictationClient(transport: transport)
        let recorder = CoordinatorTestRecorder(
            fileURL: tempDir.appendingPathComponent("dictation-\(UUID().uuidString).m4a")
        )
        let liveActivity = CoordinatorTestLiveActivityManager()
        let idleTimer = CoordinatorTestIdleTimerController(initialValue: initialIdleTimerDisabled)
        let notificationCenter = NotificationCenter()

        let coordinator = DictationCoordinator(
            settingsStore: settingsStore,
            client: client,
            recorder: recorder,
            liveActivityManager: liveActivity,
            idleTimerController: idleTimer,
            notificationCenter: notificationCenter
        )

        return TestFixture(
            coordinator: coordinator,
            settingsStore: settingsStore,
            recorder: recorder,
            liveActivity: liveActivity,
            idleTimer: idleTimer,
            transport: transport,
            notificationCenter: notificationCenter
        )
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

    @MainActor
    private func waitUntil(
        timeout: TimeInterval = 30.0,
        condition: @MainActor () -> Bool
    ) async {
        let deadline = Date().addingTimeInterval(timeout)
        while !condition() && Date() < deadline {
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
    }
}
