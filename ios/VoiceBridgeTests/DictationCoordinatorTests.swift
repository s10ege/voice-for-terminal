import AVFoundation
import SwiftUI
import UIKit
import XCTest
@testable import VoiceBridge

private final class CoordinatorTestTokenStore: TokenStoring, @unchecked Sendable {
    private let lock = NSLock()
    private var token: String?

    init(token: String? = "test-bearer-token") {
        self.token = token
    }

    func loadToken() -> String? {
        lock.withLock { token }
    }

    func saveToken(_ token: String) throws {
        lock.withLock {
            self.token = token
        }
    }
}

private final class CoordinatorTestHTTPTransport: HTTPTransport, @unchecked Sendable {
    typealias Handler = @Sendable (URLRequest) throws -> (Data, URLResponse)

    private let lock = NSLock()
    private var handler: Handler
    private(set) var requestCount = 0

    init(handler: @escaping Handler) {
        self.handler = handler
    }

    func setHandler(_ handler: @escaping Handler) {
        lock.withLock {
            self.handler = handler
        }
    }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        let currentHandler: Handler = lock.withLock {
            requestCount += 1
            return handler
        }
        return try currentHandler(request)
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

    private(set) var startListeningCount = 0
    private(set) var updateUploadingCount = 0
    private(set) var finishSentCount = 0
    private(set) var finishFailedCount = 0
    private(set) var endImmediatelyCount = 0
    private(set) var lastSentPreview: String?
    private(set) var lastFailedMessage: String?

    func startListening(startedAt: Date) async throws {
        startListeningCount += 1
        if let onStartListening {
            try await onStartListening()
        }
        if let startError {
            throw startError
        }
    }

    func updateUploading(startedAt: Date) async {
        updateUploadingCount += 1
    }

    func finishSent(startedAt: Date, preview: String) async {
        finishSentCount += 1
        lastSentPreview = preview
    }

    func finishFailed(startedAt: Date, message: String) async {
        finishFailedCount += 1
        lastFailedMessage = message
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

@MainActor
private final class StartTaskBox {
    var task: Task<Void, Error>?
}

final class DictationCoordinatorTests: XCTestCase {
    private var tempDir: URL!
    private var suiteName: String!
    private var defaults: UserDefaults!

    override func setUpWithError() throws {
        try super.setUpWithError()
        tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("voicebridge-coordinator-tests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
        suiteName = "VoiceBridgeCoordinatorTests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)!
    }

    override func tearDownWithError() throws {
        if let suiteName, let defaults {
            defaults.removePersistentDomain(forName: suiteName)
        }
        defaults = nil
        suiteName = nil
        if let tempDir {
            try? FileManager.default.removeItem(at: tempDir)
        }
        tempDir = nil
        try super.tearDownWithError()
    }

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
        XCTAssertEqual(fixture.liveActivity.lastFailedMessage, "No speech detected.")
    }

    @MainActor
    func testIdleTimerRestoredOnErrors() async throws {
        // 1. Live Activity fails to start.
        let activityFail = makeFixture(initialIdleTimerDisabled: false)
        activityFail.liveActivity.startError = VoiceBridgeError.liveActivitiesDisabled
        do {
            try await activityFail.coordinator.startRecording()
            XCTFail("Expected startRecording to throw")
        } catch let error as VoiceBridgeError {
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
            XCTAssertEqual(error, .failedToStart)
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
        uploadFail.transport.setHandler { request in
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
        XCTAssertNotNil(uploadFail.coordinator.pendingRecordingURL)
        XCTAssertEqual(uploadFail.liveActivity.finishFailedCount, 1)
    }

    @MainActor
    func testIdleTimerRestoredOnExplicitAndTaskCancellation() async throws {
        // 1. Explicit cancellation while recording.
        let explicitCancel = makeFixture(initialIdleTimerDisabled: false)
        try await explicitCancel.coordinator.startRecording()
        XCTAssertTrue(explicitCancel.idleTimer.isIdleTimerDisabled)

        await explicitCancel.coordinator.cancelRecording()
        XCTAssertFalse(explicitCancel.coordinator.isRecording)
        XCTAssertFalse(explicitCancel.idleTimer.isIdleTimerDisabled)
        XCTAssertEqual(explicitCancel.recorder.cancelCount, 1)
        XCTAssertEqual(explicitCancel.transport.requestCount, 0)
        XCTAssertEqual(explicitCancel.liveActivity.endImmediatelyCount, 1)

        // 2. Task cancellation while startListening is in flight.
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
    func testBackgroundUploadSessionDefersCompletionHandlerUntilPostUploadWorkFinishes() async throws {
        let uploadSession = BackgroundUploadSession()
        let fixture = makeFixture(initialIdleTimerDisabled: false, backgroundUploadSession: uploadSession)

        // Create a recording file that outlived an app relaunch and simulate a recovered 200 response.
        let fileName = "dictation-recovered.m4a"
        let fileURL = tempDir.appendingPathComponent(fileName)
        try Data([0x00, 0x00, 0x00, 0x18]).write(to: fileURL)

        let metadata = BackgroundUploadMetadata(
            fileName: fileName,
            startedAt: Date().addingTimeInterval(-300),
            updateLiveActivity: true
        )
        let encodedMetadata = try JSONEncoder().encode(metadata)
        let description = String(data: encodedMetadata, encoding: .utf8)

        var completionHandlerCalled = false
        uploadSession.attachBackgroundCompletionHandler(
            { completionHandlerCalled = true },
            reconnectSession: false
        )

        let chunk1 = Data(#"{"text":"five minute "#.utf8)
        let chunk2 = Data(#"dictation"}"#.utf8)
        uploadSession.handleDidReceiveData(chunk1, taskIdentifier: 42)
        uploadSession.handleDidReceiveData(chunk2, taskIdentifier: 42)

        let response = HTTPURLResponse(
            url: URL(string: "https://laptop.tailnet.ts.net/dictate")!,
            statusCode: 200,
            httpVersion: "HTTP/1.1",
            headerFields: nil
        )!
        uploadSession.handleTaskCompleted(
            taskIdentifier: 42,
            taskDescription: description,
            response: response,
            error: nil
        )
        uploadSession.handleDidFinishEvents()

        await waitUntil { completionHandlerCalled }

        XCTAssertTrue(completionHandlerCalled)
        XCTAssertFalse(FileManager.default.fileExists(atPath: fileURL.path))
        XCTAssertEqual(fixture.coordinator.lastStatusMessage, "Sent: five minute dictation")
        XCTAssertEqual(fixture.liveActivity.finishSentCount, 1)
        XCTAssertEqual(fixture.liveActivity.lastSentPreview, "five minute dictation")
    }

    @MainActor
    func testRecoveredBackgroundUploadFailureRetainsRecordingForManualRetry() async throws {
        let uploadSession = BackgroundUploadSession()
        let fixture = makeFixture(initialIdleTimerDisabled: false, backgroundUploadSession: uploadSession)

        let fileName = "dictation-failed.m4a"
        let fileURL = tempDir.appendingPathComponent(fileName)
        try Data([0x00, 0x00, 0x00, 0x18]).write(to: fileURL)

        let metadata = BackgroundUploadMetadata(
            fileName: fileName,
            startedAt: Date().addingTimeInterval(-300),
            updateLiveActivity: true
        )
        let description = String(data: try JSONEncoder().encode(metadata), encoding: .utf8)

        var completionHandlerCalled = false
        uploadSession.attachBackgroundCompletionHandler(
            { completionHandlerCalled = true },
            reconnectSession: false
        )

        let response = HTTPURLResponse(
            url: URL(string: "https://laptop.tailnet.ts.net/dictate")!,
            statusCode: 503,
            httpVersion: "HTTP/1.1",
            headerFields: nil
        )!
        uploadSession.handleTaskCompleted(
            taskIdentifier: 99,
            taskDescription: description,
            response: response,
            error: nil
        )
        uploadSession.handleDidFinishEvents()

        await waitUntil { completionHandlerCalled }

        XCTAssertTrue(completionHandlerCalled)
        XCTAssertTrue(FileManager.default.fileExists(atPath: fileURL.path))
        XCTAssertEqual(fixture.coordinator.pendingRecordingURL?.lastPathComponent, fileName)
        XCTAssertEqual(fixture.liveActivity.finishFailedCount, 1)
    }

    private struct TestFixture {
        let coordinator: DictationCoordinator
        let recorder: CoordinatorTestRecorder
        let liveActivity: CoordinatorTestLiveActivityManager
        let idleTimer: CoordinatorTestIdleTimerController
        let transport: CoordinatorTestHTTPTransport
        let notificationCenter: NotificationCenter
    }

    @MainActor
    private func makeFixture(
        initialIdleTimerDisabled: Bool,
        backgroundUploadSession: BackgroundUploadSession? = nil
    ) -> TestFixture {
        let tokenStore = CoordinatorTestTokenStore(token: "test-token")
        let settingsStore = SettingsStore(
            userDefaults: defaults,
            tokenStore: tokenStore,
            recordingsDirectory: tempDir
        )
        settingsStore.baseURLString = "https://laptop.tailnet.ts.net"

        let transport = CoordinatorTestHTTPTransport { request in
            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: 200,
                httpVersion: "HTTP/1.1",
                headerFields: nil
            )!
            return (Data(#"{"text":"hello world"}"#.utf8), response)
        }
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
            backgroundUploadSession: backgroundUploadSession,
            notificationCenter: notificationCenter
        )

        return TestFixture(
            coordinator: coordinator,
            recorder: recorder,
            liveActivity: liveActivity,
            idleTimer: idleTimer,
            transport: transport,
            notificationCenter: notificationCenter
        )
    }

    @MainActor
    private func waitUntil(
        timeout: TimeInterval = 2.0,
        condition: @MainActor () -> Bool
    ) async {
        let deadline = Date().addingTimeInterval(timeout)
        while !condition() && Date() < deadline {
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
    }
}
