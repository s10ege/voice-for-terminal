import AVFoundation
import UIKit
import XCTest
@testable import VoiceForTerminal

private final class StartTestTokenStore: TokenStoring, @unchecked Sendable {
    func loadToken() -> String? { "test-token" }
    func saveToken(_ token: String) throws {}
}

private final class StartTestTransport: HTTPTransport, @unchecked Sendable {
    private let lock = NSLock()
    private var uploads = 0
    var uploadCount: Int { lock.withLock { uploads } }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        let url = request.url!
        let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!
        if url.path() == "/health" { return (Data(#"{"ok":true}"#.utf8), response) }
        lock.withLock { uploads += 1 }
        return (Data(#"{"text":"hello"}"#.utf8), response)
    }
}

/// Follows `LiveActivityManager`: a result needs an activity and lets go of it.
@MainActor
private final class StartTestLiveActivity: LiveActivityManaging {
    var areActivitiesEnabled = true
    var onStart: (@MainActor () async -> Void)?
    var onUpload: (@MainActor () async -> Void)?
    private(set) var running = 0
    private(set) var startCount = 0
    private(set) var failedMessages: [String] = []

    func startListening(startedAt: Date) async throws {
        startCount += 1
        running += 1
        let action = onStart
        onStart = nil
        await action?()
    }

    func updateUploading(startedAt: Date, message: String?) async {
        let action = onUpload
        onUpload = nil
        await action?()
    }

    func finishSent(_ state: DictationActivityAttributes.ContentState) async { running -= 1 }

    func finishFailed(startedAt: Date, message: String, alert: Bool) async {
        failedMessages.append(message)
        if running > 0 { running -= 1 }
    }

    func dismissSent() async {}
    func dismissFailedSends() async {}
    func endImmediately() async { if running > 0 { running -= 1 } }
}

@MainActor
private final class StartTestIdleTimer: IdleTimerControlling {
    var isIdleTimerDisabled = false
}

/// A Dictation with the real `AudioRecorder` on an injected session and capture.
@MainActor
private final class StartFixture {
    let session = RecordingTestSession()
    let activity = StartTestLiveActivity()
    let transport = StartTestTransport()
    let directory: URL
    var appState: UIApplication.State = .background
    var date = Date()
    /// Answers of the next `record()` calls. Afterwards every start works.
    var answers: [Bool] = []
    /// The model of an iPhone that refuses a mixing start: `setActive` works and `record()` says no.
    var refusesMixingStarts = false
    var createsFile = true
    var onRecorderMade: (@MainActor (Int) -> Void)?
    private(set) var captures: [RecordingTestCapture] = []
    private(set) var coordinator: DictationCoordinator!

    var recordingStarts: Int { captures.filter { $0.startCount > 0 && $0.acceptsStart }.count }
    var files: [String] { (try? FileManager.default.contentsOfDirectory(atPath: directory.path)) ?? [] }

    init(directory: URL, defaults: UserDefaults) {
        self.directory = directory
        let store = SettingsStore(
            userDefaults: defaults,
            tokenStore: StartTestTokenStore(),
            recordingsDirectory: directory
        )
        store.baseURLString = "https://laptop.tailnet.ts.net"
        let recorder = AudioRecorder(recordingsDirectory: directory, session: session, makeRecorder: { [unowned self] url, _ in
            let capture = RecordingTestCapture()
            capture.acceptsStart = self.answers.isEmpty ? true : self.answers.removeFirst()
            if self.refusesMixingStarts, self.session.categories.last == .playAndRecord { capture.acceptsStart = false }
            if self.createsFile { try Data([1]).write(to: url) }
            self.captures.append(capture)
            self.onRecorderMade?(self.captures.count)
            return capture
        })
        coordinator = DictationCoordinator(
            settingsStore: store,
            client: DictationClient(transport: transport),
            recorder: recorder,
            liveActivityManager: activity,
            isMicrophonePermissionGranted: { true },
            requestMicrophonePermission: { true },
            observeAudioInterruptions: false,
            idleTimerController: StartTestIdleTimer(),
            now: { [unowned self] in MainActor.assumeIsolated { self.date } },
            appState: { [unowned self] in self.appState }
        )
    }

    func tapReachesTheButton() async { try? await coordinator.toggleDictation(trigger: .widget) }
    func tapOpensTheApp() async { await coordinator.handleIncomingURL(DictationWidgetTap.appURL) }
}

final class DictationStartTests: XCTestCase {
    private var suiteName: String!
    private var defaults: UserDefaults!
    private var tempDir: URL!

    override func setUpWithError() throws {
        try super.setUpWithError()
        suiteName = "VoiceForTerminalStartTests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)!
        tempDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        defaults.removePersistentDomain(forName: suiteName)
        try? FileManager.default.removeItem(at: tempDir)
        try super.tearDownWithError()
    }

    /// Each fixture is an app that iOS has just launched.
    @MainActor
    private func makeFixture() -> StartFixture {
        StartFixture(directory: tempDir.appendingPathComponent(UUID().uuidString, isDirectory: true), defaults: defaults)
    }

    // MARK: - A refused start

    @MainActor
    func testAStartRefusedOnceWorksOnTheSecondTry() async throws {
        for trigger in [DictationTrigger.control, .widget, .app, .link] {
            let fixture = makeFixture()
            fixture.answers = [false]
            if trigger.origin == .intent {
                try? await fixture.coordinator.toggleDictation(trigger: trigger)
            } else {
                await fixture.coordinator.startDictationFromApp(trigger: trigger)
            }
            XCTAssertTrue(fixture.coordinator.isRecording, trigger.rawValue)
            XCTAssertEqual(fixture.captures.count, 2, trigger.rawValue)
            // The recorder and the coordinator both switch the session off after a refusal.
            XCTAssertEqual(fixture.session.activations, [true, false, false, true], trigger.rawValue)
            XCTAssertEqual(fixture.files.count, 1, trigger.rawValue)
            XCTAssertEqual(fixture.activity.startCount, 1, trigger.rawValue)
            XCTAssertEqual(fixture.activity.failedMessages, [], trigger.rawValue)
            XCTAssertNil(fixture.coordinator.dictationErrorMessage, trigger.rawValue)
            XCTAssertNil(fixture.coordinator.microphoneStartErrorCode, trigger.rawValue)
        }
    }

    @MainActor
    func testAStartRefusedTwiceSaysWhatToDoAndLeavesNothingBehind() async throws {
        for (trigger, message) in [
            (DictationTrigger.control, "The microphone did not start. Open the app and start there."),
            (.app, "Unable to start microphone recording. End calls, close other apps that use the microphone and try again."),
        ] {
            let fixture = makeFixture()
            fixture.answers = [false, false]
            if trigger == .control {
                do {
                    try await fixture.coordinator.toggleDictation()
                    XCTFail("Expected a refused start")
                } catch {
                    XCTAssertEqual(error.localizedDescription, message)
                }
            } else {
                await fixture.coordinator.startDictationFromApp()
            }
            XCTAssertEqual(fixture.captures.count, 2, "One second try, not more")
            XCTAssertFalse(fixture.coordinator.isRecording)
            XCTAssertEqual(fixture.coordinator.dictationErrorMessage, message)
            XCTAssertEqual(fixture.activity.failedMessages, [message])
            XCTAssertEqual(fixture.activity.running, 0)
            XCTAssertEqual(fixture.session.activations.last, false)
            XCTAssertEqual(fixture.files, [])

            try await fixture.coordinator.toggleDictation()
            XCTAssertTrue(fixture.coordinator.isRecording)
            XCTAssertNil(fixture.coordinator.dictationErrorMessage)
            XCTAssertNil(fixture.coordinator.microphoneStartErrorCode)
        }
    }

    /// The five minutes between two Dictations: nothing of the first one is left for the second.
    @MainActor
    func testAStartMinutesAfterASentDictationBeginsLikeTheFirst() async throws {
        let fixture = makeFixture()
        try await fixture.coordinator.toggleDictation()
        try await fixture.coordinator.toggleDictation()
        XCTAssertEqual(fixture.transport.uploadCount, 1)
        XCTAssertEqual(fixture.session.activations, [true, false])
        XCTAssertEqual(fixture.activity.running, 0)
        XCTAssertEqual(fixture.files, [])

        fixture.date += 300
        try await fixture.coordinator.toggleDictation()
        XCTAssertTrue(fixture.coordinator.isRecording)
        XCTAssertEqual(fixture.session.activations, [true, false, true])
        XCTAssertEqual(fixture.session.categories, [.playAndRecord, .playAndRecord])
    }

    // MARK: - The code in the app

    @MainActor
    func testTheCodeNamesWhereAndHowTheStartFailed() async {
        let cases: [(DictationTrigger, UIApplication.State, Bool, Bool, Bool, TimeInterval, String)] = [
            (.control, .background, false, true, true, 0, "control-back-N1-P0-M1-F1"),
            (.control, .background, true, true, true, 300, "control-back-N0-P1-M1-F1"),
            (.widget, .background, false, false, false, 300, "widget-back-N0-P0-M0-F0"),
            (.widgetLink, .inactive, false, true, true, 0, "widgetlink-between-N1-P0-M1-F1"),
            (.link, .inactive, false, true, true, 0, "link-between-N1-P0-M1-F1"),
            (.app, .active, true, true, true, 300, "app-front-N0-P1-M1-F1"),
        ]
        for (trigger, state, playing, input, file, age, code) in cases {
            let fixture = makeFixture()
            fixture.answers = [false, false]
            fixture.appState = state
            fixture.session.isOtherAudioPlaying = playing
            fixture.session.isInputAvailable = input
            fixture.createsFile = file
            fixture.date += age
            if trigger.origin == .intent {
                try? await fixture.coordinator.toggleDictation(trigger: trigger)
            } else {
                await fixture.coordinator.startDictationFromApp(trigger: trigger)
            }
            XCTAssertEqual(
                fixture.coordinator.microphoneStartErrorCode,
                "AVAudioRecorder \(code)-T\(DictationCoordinator.maxStartAttempts)"
            )
            XCTAssertFalse(fixture.activity.failedMessages.contains { $0.contains(code) })
        }
    }

    /// The real recorder gives no error for this either. That it left no file is all that can be told.
    @MainActor
    func testTheRealRecorderOnlySaysNoWhenItsFileCannotBeCreated() {
        let recorder = AudioRecorder(recordingsDirectory: tempDir.appendingPathComponent("gone"), session: RecordingTestSession(), makeRecorder: { url, settings in
            try FileManager.default.removeItem(at: url.deletingLastPathComponent())
            return try AVAudioRecorder(url: url, settings: settings)
        })
        XCTAssertThrowsError(try recorder.startRecording { _ in }) { error in
            XCTAssertTrue(AudioRecorderError.isRefusedByRecorder(error))
            XCTAssertEqual((error as? RecordingStartFailure)?.fileWasCreated, false)
        }
    }

    @MainActor
    func testARefusalWithANumberIsNotTriedAgainAndHasTheSameParts() async {
        let fixture = makeFixture()
        fixture.session.failure = .activation
        try? await fixture.coordinator.toggleDictation()
        XCTAssertEqual(fixture.session.activations.filter { $0 }.count, 1)
        XCTAssertEqual(fixture.captures.count, 0)
        XCTAssertEqual(fixture.coordinator.microphoneStartErrorCode, "AVAudioSession 560557684 control-back-N1-P0-M1-T1")
    }

    // MARK: - One tap on the round widget

    @MainActor
    func testATapThatOnlyOpensTheAppRecordsThere() async {
        let fixture = makeFixture()
        await fixture.tapOpensTheApp()
        XCTAssertTrue(fixture.coordinator.isRecording)
        XCTAssertEqual(fixture.session.categories, [.record])
    }

    @MainActor
    func testATapThatArrivesBothWaysStartsOneDictation() async {
        for appFirst in [true, false] {
            let fixture = makeFixture()
            if appFirst {
                await fixture.tapOpensTheApp()
                await fixture.tapReachesTheButton()
            } else {
                await fixture.tapReachesTheButton()
                await fixture.tapOpensTheApp()
            }
            XCTAssertTrue(fixture.coordinator.isRecording, "App first: \(appFirst)")
            XCTAssertEqual(fixture.recordingStarts, 1, "App first: \(appFirst)")
            XCTAssertEqual(fixture.activity.startCount, 1, "App first: \(appFirst)")
            XCTAssertEqual(fixture.transport.uploadCount, 0, "App first: \(appFirst)")
        }
    }

    /// Also the order in which iOS launches the app for the tap: both ways reach a new app at once.
    @MainActor
    func testASecondWayDuringTheStartDoesNotStartOrStop() async {
        for appFirst in [true, false] {
            let fixture = makeFixture()
            fixture.activity.onStart = {
                if appFirst { await fixture.tapReachesTheButton() } else { await fixture.tapOpensTheApp() }
            }
            if appFirst { await fixture.tapOpensTheApp() } else { await fixture.tapReachesTheButton() }
            XCTAssertTrue(fixture.coordinator.isRecording, "App first: \(appFirst)")
            XCTAssertEqual(fixture.recordingStarts, 1, "App first: \(appFirst)")
            XCTAssertEqual(fixture.activity.startCount, 1, "App first: \(appFirst)")
            XCTAssertEqual(fixture.transport.uploadCount, 0, "App first: \(appFirst)")
        }
        for _ in 0..<20 {
            let fixture = makeFixture()
            async let button: Void = fixture.tapReachesTheButton()
            async let app: Void = fixture.tapOpensTheApp()
            _ = await (button, app)
            XCTAssertTrue(fixture.coordinator.isRecording)
            XCTAssertEqual(fixture.recordingStarts, 1)
            XCTAssertEqual(fixture.transport.uploadCount, 0)
        }
    }

    @MainActor
    func testATapRefusedInTheBackgroundRecordsInTheAppThatOpens() async {
        for opensDuringTheStart in [true, false] {
            let fixture = makeFixture()
            fixture.refusesMixingStarts = true
            if opensDuringTheStart {
                fixture.activity.onStart = { await fixture.tapOpensTheApp() }
                await fixture.tapReachesTheButton()
            } else {
                await fixture.tapReachesTheButton()
                XCTAssertFalse(fixture.coordinator.isRecording)
                await fixture.tapOpensTheApp()
            }
            XCTAssertTrue(fixture.coordinator.isRecording, "During the start: \(opensDuringTheStart)")
            XCTAssertEqual(fixture.recordingStarts, 1)
            XCTAssertEqual(fixture.session.categories.last, .record)
            XCTAssertEqual(fixture.activity.running, 1)
            XCTAssertNil(fixture.coordinator.dictationErrorMessage)
            XCTAssertNil(fixture.coordinator.microphoneStartErrorCode)
            await fixture.coordinator.stopAndUpload()
            XCTAssertEqual(fixture.activity.running, 0)
        }
    }

    @MainActor
    func testAnotherPressDuringTheStartDoesNotLoseTheTap() async {
        let fixture = makeFixture()
        fixture.refusesMixingStarts = true
        fixture.activity.onStart = {
            await fixture.tapOpensTheApp()
            await fixture.tapReachesTheButton()
            try? await fixture.coordinator.toggleDictation()
        }
        await fixture.tapReachesTheButton()
        XCTAssertTrue(fixture.coordinator.isRecording)
        XCTAssertEqual(fixture.recordingStarts, 1)
        XCTAssertEqual(fixture.activity.running, 1)
    }

    @MainActor
    func testACancelledStartReportsTheRefusalOrRecordsInTheAppThatOpened() async {
        for appOpened in [false, true] {
            let fixture = makeFixture()
            fixture.refusesMixingStarts = true
            if appOpened { fixture.activity.onStart = { await fixture.tapOpensTheApp() } }
            var press: Task<Void, Never>?
            fixture.onRecorderMade = { count in if count == 1 { press?.cancel() } }
            press = Task { await fixture.tapReachesTheButton() }
            await press?.value
            XCTAssertEqual(fixture.coordinator.isRecording, appOpened)
            XCTAssertEqual(fixture.activity.running, appOpened ? 1 : 0)
            XCTAssertEqual(
                fixture.coordinator.microphoneStartErrorCode,
                appOpened ? nil : "AVAudioRecorder widget-back-N1-P0-M1-F1-T1"
            )
            XCTAssertEqual(
                fixture.coordinator.dictationErrorMessage,
                appOpened ? nil : "The microphone did not start. Open the app and start there."
            )
        }
    }

    @MainActor
    func testANewTapSoonAfterAStopIsNotTakenForTheOldOne() async {
        let fixture = makeFixture()
        await fixture.tapOpensTheApp()
        fixture.date += 1
        await fixture.coordinator.stopAndUpload()
        fixture.date += 1
        await fixture.tapReachesTheButton()
        XCTAssertTrue(fixture.coordinator.isRecording)

        await fixture.tapReachesTheButton()
        await fixture.tapOpensTheApp()
        XCTAssertFalse(fixture.coordinator.isRecording)
        await fixture.tapOpensTheApp()
        XCTAssertTrue(fixture.coordinator.isRecording)
    }

    @MainActor
    func testATapDuringADictationStopsAndSendsOnceInEveryOrder() async throws {
        for order in ["button", "button, app", "button, app during the send", "app, button"] {
            let fixture = makeFixture()
            try await fixture.coordinator.toggleDictation()
            fixture.date += 60
            if order == "button, app during the send" {
                fixture.activity.onUpload = { await fixture.tapOpensTheApp() }
            }
            if order == "app, button" { await fixture.tapOpensTheApp() }
            await fixture.tapReachesTheButton()
            if order == "button, app" { await fixture.tapOpensTheApp() }
            XCTAssertFalse(fixture.coordinator.isRecording, order)
            XCTAssertEqual(fixture.recordingStarts, 1, order)
            XCTAssertEqual(fixture.transport.uploadCount, 1, order)
            XCTAssertNil(fixture.coordinator.dictationErrorMessage, order)
            XCTAssertEqual(fixture.activity.running, 0, order)
        }
    }

    @MainActor
    func testLaterTapsAndOtherTriggersKeepTheirMeaning() async throws {
        let fixture = makeFixture()
        await fixture.tapOpensTheApp()
        fixture.date += 5
        await fixture.tapReachesTheButton()
        XCTAssertFalse(fixture.coordinator.isRecording)
        XCTAssertEqual(fixture.transport.uploadCount, 1)

        // A notification is never part of the tap on the widget.
        await fixture.coordinator.handleIncomingURL(URL(string: "voice-for-terminal://dictate")!)
        XCTAssertTrue(fixture.coordinator.isRecording)
        // Neither is the control.
        try await fixture.coordinator.toggleDictation()
        XCTAssertFalse(fixture.coordinator.isRecording)

        fixture.date += 5
        await fixture.tapOpensTheApp()
        XCTAssertTrue(fixture.coordinator.isRecording)
    }
}
