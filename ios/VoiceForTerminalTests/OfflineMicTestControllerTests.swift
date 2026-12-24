import AVFoundation
import XCTest
@testable import VoiceForTerminal

@MainActor
private final class MockMeteredAudioRecorder: MeteredAudioRecording {
    var currentDuration: TimeInterval = 0
    var startError: Error?
    var nextFileURL: URL
    private(set) var startCount = 0
    private(set) var stopCount = 0
    private(set) var cancelCount = 0
    private(set) var lastDeactivateSession: Bool?

    private var activeURL: URL?
    private var onMeter: (@MainActor (_ powerDB: Float, _ duration: TimeInterval) -> Void)?
    private var onAutoStop: (@MainActor (SilenceDetector.StopReason) -> Void)?

    init(fileURL: URL) {
        self.nextFileURL = fileURL
    }

    func startRecording(
        onMeter: @escaping @MainActor (_ powerDB: Float, _ duration: TimeInterval) -> Void,
        onAutoStop: @escaping @MainActor (SilenceDetector.StopReason) -> Void
    ) throws -> URL {
        startCount += 1
        if let startError {
            throw startError
        }
        try Data([0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70]).write(to: nextFileURL)
        activeURL = nextFileURL
        self.onMeter = onMeter
        self.onAutoStop = onAutoStop
        return nextFileURL
    }

    func stopRecording(deactivateSession: Bool) -> URL? {
        stopCount += 1
        lastDeactivateSession = deactivateSession
        let url = activeURL
        activeURL = nil
        onMeter = nil
        onAutoStop = nil
        return url
    }

    func cancelRecording(deactivateSession: Bool) {
        cancelCount += 1
        lastDeactivateSession = deactivateSession
        if let url = activeURL {
            try? FileManager.default.removeItem(at: url)
        }
        activeURL = nil
        onMeter = nil
        onAutoStop = nil
    }

    func emitMeter(powerDB: Float, duration: TimeInterval) {
        currentDuration = duration
        onMeter?(powerDB, duration)
    }

    func emitAutoStop(_ reason: SilenceDetector.StopReason) {
        let callback = onAutoStop
        onAutoStop = nil
        onMeter = nil
        callback?(reason)
    }
}

@MainActor
private final class MockAudioClipPlayer: AudioPlaying {
    var startError: Error?
    private(set) var playedURLs: [URL] = []
    private(set) var stopCount = 0
    private(set) var lastDeactivateSession: Bool?
    private var onFinish: (@MainActor (Bool) -> Void)?

    func startPlaying(
        url: URL,
        onFinish: @escaping @MainActor (Bool) -> Void
    ) throws {
        if let startError {
            throw startError
        }
        playedURLs.append(url)
        self.onFinish = onFinish
    }

    func stopPlaying(deactivateSession: Bool) {
        stopCount += 1
        lastDeactivateSession = deactivateSession
        onFinish = nil
    }

    func finishPlayback(successfully: Bool) {
        let callback = onFinish
        onFinish = nil
        callback?(successfully)
    }
}

@MainActor
private final class MockIdleTimerController: IdleTimerControlling {
    var isIdleTimerDisabled: Bool = false {
        didSet {
            assignedValues.append(isIdleTimerDisabled)
        }
    }
    private(set) var assignedValues: [Bool] = []
}

final class OfflineMicTestControllerTests: XCTestCase {
    private var tempDir: URL!

    override func setUpWithError() throws {
        try super.setUpWithError()
        tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("voice-for-terminal-mictest-tests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        if let tempDir {
            try? FileManager.default.removeItem(at: tempDir)
        }
        tempDir = nil
        try super.tearDownWithError()
    }

    @MainActor
    func testNormalizedLevelMapsDecibelsIntoUnitRange() {
        XCTAssertEqual(OfflineMicTestController.normalizedLevel(powerDB: -160), 0.0, accuracy: 0.0001)
        XCTAssertEqual(OfflineMicTestController.normalizedLevel(powerDB: -60), 0.0, accuracy: 0.0001)
        XCTAssertEqual(OfflineMicTestController.normalizedLevel(powerDB: -45), 0.25, accuracy: 0.0001)
        XCTAssertEqual(OfflineMicTestController.normalizedLevel(powerDB: -30), 0.5, accuracy: 0.0001)
        XCTAssertEqual(OfflineMicTestController.normalizedLevel(powerDB: 0), 1.0, accuracy: 0.0001)
        XCTAssertEqual(OfflineMicTestController.normalizedLevel(powerDB: 6), 1.0, accuracy: 0.0001)
        XCTAssertEqual(OfflineMicTestController.normalizedLevel(powerDB: .nan), 0.0, accuracy: 0.0001)
        XCTAssertEqual(OfflineMicTestController.normalizedLevel(powerDB: .infinity), 0.0, accuracy: 0.0001)
        XCTAssertEqual(OfflineMicTestController.normalizedLevel(powerDB: -.infinity), 0.0, accuracy: 0.0001)
        XCTAssertEqual(OfflineMicTestController.normalizedLevel(powerDB: -20, minDB: 0), 0.0, accuracy: 0.0001)
    }

    @MainActor
    func testFormattedDurationFormatsMinutesSecondsAndTenths() {
        XCTAssertEqual(OfflineMicTestController.formattedDuration(0), "0:00.0")
        XCTAssertEqual(OfflineMicTestController.formattedDuration(0.05), "0:00.0")
        XCTAssertEqual(OfflineMicTestController.formattedDuration(0.1), "0:00.1")
        XCTAssertEqual(OfflineMicTestController.formattedDuration(4.29), "0:04.2")
        XCTAssertEqual(OfflineMicTestController.formattedDuration(65.4), "1:05.4")
        XCTAssertEqual(OfflineMicTestController.formattedDuration(-3.0), "0:00.0")
        XCTAssertEqual(OfflineMicTestController.formattedDuration(.nan), "0:00.0")
        XCTAssertEqual(OfflineMicTestController.formattedDuration(.infinity), "0:00.0")
    }

    @MainActor
    func testPermissionDeniedDoesNotStartRecorder() async {
        let recorder = MockMeteredAudioRecorder(fileURL: tempDir.appendingPathComponent("clip1.m4a"))
        let player = MockAudioClipPlayer()
        let controller = OfflineMicTestController(
            recorder: recorder,
            player: player,
            requestPermission: { false },
            clipsDirectory: tempDir,
            observeAudioInterruptions: false
        )

        await controller.startRecording()

        XCTAssertFalse(controller.isRecording)
        XCTAssertEqual(recorder.startCount, 0)
        XCTAssertNotNil(controller.errorMessage)
    }

    @MainActor
    func testLiveMeteringAndAutoStopAfterSilenceRetainsClip() async {
        let clipURL = tempDir.appendingPathComponent("clip-silence.m4a")
        let recorder = MockMeteredAudioRecorder(fileURL: clipURL)
        let player = MockAudioClipPlayer()
        let controller = OfflineMicTestController(
            recorder: recorder,
            player: player,
            requestPermission: { true },
            clipsDirectory: tempDir,
            observeAudioInterruptions: false
        )

        await controller.startRecording()
        XCTAssertTrue(controller.isRecording)
        XCTAssertEqual(recorder.startCount, 1)

        recorder.emitMeter(powerDB: -45.0, duration: 0.4)
        XCTAssertFalse(controller.isSpeechLevel)
        XCTAssertEqual(controller.normalizedLevel, 0.25, accuracy: 0.0001)
        XCTAssertEqual(controller.duration, 0.4, accuracy: 0.0001)

        recorder.emitMeter(powerDB: -15.0, duration: 1.5)
        XCTAssertTrue(controller.isSpeechLevel)
        XCTAssertEqual(controller.normalizedLevel, 0.75, accuracy: 0.0001)
        XCTAssertEqual(controller.duration, 1.5, accuracy: 0.0001)

        recorder.currentDuration = 3.5
        recorder.emitAutoStop(.silenceAfterSpeech)

        XCTAssertFalse(controller.isRecording)
        XCTAssertFalse(controller.isSpeechLevel)
        XCTAssertEqual(controller.normalizedLevel, 0.0, accuracy: 0.0001)
        XCTAssertEqual(controller.duration, 3.5, accuracy: 0.0001)
        XCTAssertEqual(controller.recordedClipURL, clipURL)
        XCTAssertEqual(recorder.stopCount, 1)
        XCTAssertNotNil(controller.statusMessage)
    }

    @MainActor
    func testNoSpeechTimeoutCancelsClipWithoutKeepingFile() async {
        let clipURL = tempDir.appendingPathComponent("clip-nospeech.m4a")
        let recorder = MockMeteredAudioRecorder(fileURL: clipURL)
        let player = MockAudioClipPlayer()
        let controller = OfflineMicTestController(
            recorder: recorder,
            player: player,
            requestPermission: { true },
            clipsDirectory: tempDir,
            observeAudioInterruptions: false
        )

        await controller.startRecording()
        recorder.emitMeter(powerDB: -60.0, duration: 8.0)
        recorder.emitAutoStop(.noSpeechTimeout)

        XCTAssertFalse(controller.isRecording)
        XCTAssertNil(controller.recordedClipURL)
        XCTAssertEqual(recorder.cancelCount, 1)
        XCTAssertFalse(FileManager.default.fileExists(atPath: clipURL.path))
        XCTAssertEqual(controller.statusMessage, "No speech detected (auto-stopped after 8s).")
    }

    @MainActor
    func testMaxDurationAutoStopRetainsClip() async {
        let clipURL = tempDir.appendingPathComponent("clip-max.m4a")
        let recorder = MockMeteredAudioRecorder(fileURL: clipURL)
        let player = MockAudioClipPlayer()
        let controller = OfflineMicTestController(
            recorder: recorder,
            player: player,
            requestPermission: { true },
            clipsDirectory: tempDir,
            observeAudioInterruptions: false
        )

        await controller.startRecording()
        recorder.currentDuration = 300.0
        recorder.emitAutoStop(.maxDurationReached)

        XCTAssertFalse(controller.isRecording)
        XCTAssertEqual(controller.recordedClipURL, clipURL)
        XCTAssertEqual(controller.duration, 300.0, accuracy: 0.0001)
        XCTAssertEqual(controller.statusMessage, "Reached 5-minute limit. Tap Play to listen.")
    }

    @MainActor
    func testManualStopPlaybackAndDiscardLifecycle() async {
        let clipURL = tempDir.appendingPathComponent("clip-manual.m4a")
        let recorder = MockMeteredAudioRecorder(fileURL: clipURL)
        let player = MockAudioClipPlayer()
        let controller = OfflineMicTestController(
            recorder: recorder,
            player: player,
            requestPermission: { true },
            clipsDirectory: tempDir,
            observeAudioInterruptions: false
        )

        await controller.toggleRecording()
        recorder.currentDuration = 2.3
        await controller.toggleRecording()

        XCTAssertFalse(controller.isRecording)
        XCTAssertEqual(controller.recordedClipURL, clipURL)
        XCTAssertEqual(controller.duration, 2.3, accuracy: 0.0001)

        controller.togglePlayback()
        XCTAssertTrue(controller.isPlaying)
        XCTAssertEqual(player.playedURLs, [clipURL])
        XCTAssertNil(controller.errorMessage)

        player.finishPlayback(successfully: true)
        XCTAssertFalse(controller.isPlaying)
        XCTAssertNil(controller.errorMessage)

        controller.togglePlayback()
        XCTAssertTrue(controller.isPlaying)
        controller.togglePlayback()
        XCTAssertFalse(controller.isPlaying)
        XCTAssertEqual(player.stopCount, 1)

        controller.togglePlayback()
        player.finishPlayback(successfully: false)
        XCTAssertFalse(controller.isPlaying)
        XCTAssertNotNil(controller.errorMessage)

        controller.discardClip()
        XCTAssertNil(controller.recordedClipURL)
        XCTAssertEqual(controller.duration, 0, accuracy: 0.0001)
        XCTAssertNil(controller.statusMessage)
        XCTAssertNil(controller.errorMessage)
        XCTAssertFalse(FileManager.default.fileExists(atPath: clipURL.path))
    }

    @MainActor
    func testStartingNewRecordingStopsPlaybackAndRemovesPreviousClip() async {
        let firstClip = tempDir.appendingPathComponent("clip-first.m4a")
        let secondClip = tempDir.appendingPathComponent("clip-second.m4a")
        let recorder = MockMeteredAudioRecorder(fileURL: firstClip)
        let player = MockAudioClipPlayer()
        let controller = OfflineMicTestController(
            recorder: recorder,
            player: player,
            requestPermission: { true },
            clipsDirectory: tempDir,
            observeAudioInterruptions: false
        )

        await controller.startRecording()
        controller.stopRecording()
        controller.startPlayback()
        XCTAssertTrue(controller.isPlaying)
        XCTAssertTrue(FileManager.default.fileExists(atPath: firstClip.path))

        recorder.nextFileURL = secondClip
        await controller.startRecording()

        XCTAssertFalse(controller.isPlaying)
        XCTAssertEqual(player.stopCount, 1)
        XCTAssertTrue(controller.isRecording)
        XCTAssertFalse(FileManager.default.fileExists(atPath: firstClip.path))

        controller.stopAll(deactivateAudioSession: false)
        XCTAssertFalse(controller.isRecording)
        XCTAssertEqual(recorder.cancelCount, 1)
        XCTAssertEqual(recorder.lastDeactivateSession, false)
    }

    @MainActor
    func testScreenStaysAwakeOnlyWhileRecording() async {
        let endings: [(String, @MainActor (OfflineMicTestController, MockMeteredAudioRecorder) -> Void)] = [
            ("manual stop", { controller, _ in controller.stopRecording() }),
            ("silence", { _, recorder in recorder.emitAutoStop(.silenceAfterSpeech) }),
            ("no speech", { _, recorder in recorder.emitAutoStop(.noSpeechTimeout) }),
            ("time limit", { _, recorder in recorder.emitAutoStop(.maxDurationReached) }),
            ("interrupted", { _, recorder in recorder.emitAutoStop(.interrupted) }),
            ("stop all", { controller, _ in controller.stopAll() }),
            ("discard", { controller, _ in controller.discardClip() }),
        ]
        for (name, end) in endings {
            let recorder = MockMeteredAudioRecorder(fileURL: tempDir.appendingPathComponent("clip-awake.m4a"))
            let idleTimer = MockIdleTimerController()
            let controller = OfflineMicTestController(
                recorder: recorder,
                player: MockAudioClipPlayer(),
                requestPermission: { true },
                clipsDirectory: tempDir,
                observeAudioInterruptions: false,
                idleTimerController: idleTimer
            )

            await controller.startRecording()
            XCTAssertTrue(controller.isRecording, name)
            XCTAssertTrue(idleTimer.isIdleTimerDisabled, name)

            end(controller, recorder)
            XCTAssertFalse(controller.isRecording, name)
            XCTAssertFalse(idleTimer.isIdleTimerDisabled, name)
        }
    }

    @MainActor
    func testScreenCanSleepAfterAFailedStart() async {
        let recorder = MockMeteredAudioRecorder(fileURL: tempDir.appendingPathComponent("clip-failed.m4a"))
        recorder.startError = AudioRecorderError.failedToStart
        let idleTimer = MockIdleTimerController()
        let controller = OfflineMicTestController(
            recorder: recorder,
            player: MockAudioClipPlayer(),
            requestPermission: { true },
            clipsDirectory: tempDir,
            observeAudioInterruptions: false,
            idleTimerController: idleTimer
        )

        await controller.startRecording()

        XCTAssertFalse(controller.isRecording)
        XCTAssertEqual(idleTimer.assignedValues, [true, false])
    }

    @MainActor
    func testScreenCanSleepAfterAnAudioInterruption() async {
        let idleTimer = MockIdleTimerController()
        let controller = OfflineMicTestController(
            recorder: MockMeteredAudioRecorder(fileURL: tempDir.appendingPathComponent("clip-interrupted.m4a")),
            player: MockAudioClipPlayer(),
            requestPermission: { true },
            clipsDirectory: tempDir,
            idleTimerController: idleTimer
        )

        await controller.startRecording()
        XCTAssertTrue(idleTimer.isIdleTimerDisabled)

        NotificationCenter.default.post(
            name: AVAudioSession.interruptionNotification,
            object: AVAudioSession.sharedInstance(),
            userInfo: [
                AVAudioSessionInterruptionTypeKey: AVAudioSession.InterruptionType.began.rawValue,
            ]
        )
        let deadline = Date().addingTimeInterval(30.0)
        while controller.isRecording && Date() < deadline {
            try? await Task.sleep(nanoseconds: 10_000_000)
        }

        XCTAssertFalse(controller.isRecording)
        XCTAssertFalse(idleTimer.isIdleTimerDisabled)
    }

    @MainActor
    func testStopAllSaysThatTheRecordingWasDeletedAndDiscardDoesNot() async {
        let clipURL = tempDir.appendingPathComponent("clip-stopped.m4a")
        let controller = OfflineMicTestController(
            recorder: MockMeteredAudioRecorder(fileURL: clipURL),
            player: MockAudioClipPlayer(),
            requestPermission: { true },
            clipsDirectory: tempDir,
            observeAudioInterruptions: false,
            idleTimerController: MockIdleTimerController()
        )

        controller.stopAll()
        XCTAssertNil(controller.statusMessage)

        await controller.startRecording()
        controller.stopAll()
        XCTAssertEqual(controller.statusMessage, "Mic test stopped. The recording was deleted.")
        XCTAssertNil(controller.recordedClipURL)
        XCTAssertFalse(FileManager.default.fileExists(atPath: clipURL.path))

        await controller.startRecording()
        controller.discardClip()
        XCTAssertNil(controller.statusMessage)
    }

    @MainActor
    func testClipsLeftByPreviousLaunchAreRemovedOnInit() throws {
        let orphanedClip = tempDir.appendingPathComponent("mictest-orphan.m4a")
        try Data([0x00, 0x00, 0x00, 0x18]).write(to: orphanedClip)

        let controller = OfflineMicTestController(
            recorder: MockMeteredAudioRecorder(fileURL: tempDir.appendingPathComponent("clip-new.m4a")),
            player: MockAudioClipPlayer(),
            requestPermission: { true },
            clipsDirectory: tempDir,
            observeAudioInterruptions: false
        )

        XCTAssertNil(controller.recordedClipURL)
        XCTAssertFalse(FileManager.default.fileExists(atPath: orphanedClip.path))
    }

    @MainActor
    func testPlaybackReportsMissingClipFile() async {
        let clipURL = tempDir.appendingPathComponent("clip-missing.m4a")
        let recorder = MockMeteredAudioRecorder(fileURL: clipURL)
        let player = MockAudioClipPlayer()
        let controller = OfflineMicTestController(
            recorder: recorder,
            player: player,
            requestPermission: { true },
            clipsDirectory: tempDir,
            observeAudioInterruptions: false
        )

        await controller.startRecording()
        controller.stopRecording()
        try? FileManager.default.removeItem(at: clipURL)

        controller.startPlayback()

        XCTAssertFalse(controller.isPlaying)
        XCTAssertNil(controller.recordedClipURL)
        XCTAssertTrue(player.playedURLs.isEmpty)
        XCTAssertNotNil(controller.errorMessage)
    }

    @MainActor
    func testFailedStartUsesTheSameTextsAsADictation() async {
        for (code, message) in [
            (AVAudioSession.ErrorCode.insufficientPriority, "Another app or a call is using the microphone. Try again afterwards."),
            (.cannotInterruptOthers, "Unable to start microphone recording. End calls, close other apps that use the microphone and try again."),
        ] {
            let recorder = MockMeteredAudioRecorder(fileURL: tempDir.appendingPathComponent("clip.m4a"))
            recorder.startError = NSError(
                domain: NSOSStatusErrorDomain,
                code: Int(code.rawValue),
                userInfo: [NSLocalizedDescriptionKey: "Session activation failed"]
            )
            let controller = OfflineMicTestController(
                recorder: recorder,
                player: MockAudioClipPlayer(),
                requestPermission: { true },
                clipsDirectory: tempDir,
                observeAudioInterruptions: false
            )
            await controller.startRecording()
            XCTAssertFalse(controller.isRecording)
            XCTAssertEqual(controller.errorMessage, message)
        }
    }

    func testLiveActivityTranscriptPreviewIsPrivacySensitive() {
        let now = Date()
        XCTAssertFalse(DictationActivityAttributes.ContentState.listening(startedAt: now).isDetailPrivacySensitive)
        XCTAssertFalse(DictationActivityAttributes.ContentState.uploading(startedAt: now).isDetailPrivacySensitive)
        XCTAssertFalse(DictationActivityAttributes.ContentState.failed(startedAt: now, message: "Timeout").isDetailPrivacySensitive)
        XCTAssertTrue(DictationActivityAttributes.ContentState.sent(startedAt: now, preview: "Secret message").isDetailPrivacySensitive)
        XCTAssertTrue(DictationActivityAttributes.ContentState.sent(startedAt: now, preview: "").isDetailPrivacySensitive)
    }
}
