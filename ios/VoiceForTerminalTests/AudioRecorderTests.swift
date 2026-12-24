import AVFoundation
import XCTest
@testable import VoiceForTerminal

@MainActor
final class RecordingTestSession: RecordingAudioSession {
    enum Failure {
        case category, activation
    }

    var failure: Failure?
    var isOtherAudioPlaying = false
    var isInputAvailable = true
    private(set) var categories: [AVAudioSession.Category] = []
    private(set) var modes: [AVAudioSession.Mode] = []
    private(set) var categoryOptions: [AVAudioSession.CategoryOptions] = []
    private(set) var activations: [Bool] = []
    private(set) var activationOptions: [AVAudioSession.SetActiveOptions] = []

    func setCategory(_ category: AVAudioSession.Category, mode: AVAudioSession.Mode, options: AVAudioSession.CategoryOptions) throws {
        categories.append(category)
        modes.append(mode)
        categoryOptions.append(options)
        if failure == .category { throw Self.error }
    }

    func setActive(_ active: Bool, options: AVAudioSession.SetActiveOptions) throws {
        activations.append(active)
        activationOptions.append(options)
        if active, failure == .activation { throw Self.error }
    }

    static var error: NSError {
        NSError(domain: NSOSStatusErrorDomain, code: Int(AVAudioSession.ErrorCode.cannotInterruptOthers.rawValue))
    }
}

@MainActor
final class RecordingTestCapture: AudioCapturing {
    var currentTime: TimeInterval = 0
    var isRecording = false
    var isMeteringEnabled = false
    var acceptsStart = true
    private(set) var startCount = 0

    func record() -> Bool {
        startCount += 1
        isRecording = acceptsStart
        return acceptsStart
    }

    func stop() { isRecording = false }
    func updateMeters() {}
    func averagePower(forChannel channelNumber: Int) -> Float { -160 }
}

final class AudioRecorderTests: XCTestCase {
    private var tempDir: URL!

    override func setUpWithError() throws {
        try super.setUpWithError()
        tempDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try FileManager.default.removeItem(at: tempDir)
        tempDir = nil
        try super.tearDownWithError()
    }

    @MainActor
    func testEveryFailingStartStepDeactivatesWithoutRetrying() throws {
        for step in ["directory", "category", "activation", "creation", "record"] {
            let session = RecordingTestSession()
            let capture = RecordingTestCapture()
            var directory = tempDir.appendingPathComponent(step, isDirectory: true)
            if step == "directory" {
                let blocker = tempDir.appendingPathComponent("file")
                try Data().write(to: blocker)
                directory = blocker.appendingPathComponent("clips", isDirectory: true)
            }
            if step == "category" { session.failure = .category }
            if step == "activation" { session.failure = .activation }
            capture.acceptsStart = step != "record"
            var creationCount = 0
            var attemptedURL: URL?
            let recorder = AudioRecorder(recordingsDirectory: directory, session: session, makeRecorder: { url, _ in
                creationCount += 1
                attemptedURL = url
                try Data([1]).write(to: url)
                if step == "creation", creationCount == 1 { throw RecordingTestSession.error }
                return capture
            })

            XCTAssertThrowsError(try recorder.startRecording { _ in XCTFail("Unexpected auto-stop") }, step)
            XCTAssertEqual(session.activations.filter { !$0 }.count, 1, step)
            XCTAssertEqual(session.activationOptions.last, .notifyOthersOnDeactivation, step)
            XCTAssertEqual(creationCount, ["creation", "record"].contains(step) ? 1 : 0, step)
            XCTAssertEqual(capture.startCount, step == "record" ? 1 : 0, step)
            XCTAssertFalse(capture.isRecording, step)
            if let attemptedURL {
                XCTAssertFalse(FileManager.default.fileExists(atPath: attemptedURL.path), step)
            }

            if step != "directory" {
                session.failure = nil
                capture.acceptsStart = true
                _ = try recorder.startRecording { _ in }
                XCTAssertTrue(capture.isRecording, step)
                recorder.cancelRecording()
            }
        }
    }

    @MainActor
    func testRecordingsAreLeftOutOfBackups() throws {
        // tempDir already exists, like the folder of an earlier version.
        for directory in [tempDir!, tempDir.appendingPathComponent("new", isDirectory: true)] {
            let recorder = AudioRecorder(
                recordingsDirectory: directory,
                session: RecordingTestSession(),
                makeRecorder: { _, _ in RecordingTestCapture() }
            )
            _ = try recorder.startRecording { _ in }
            recorder.cancelRecording()
            // A new URL, because a URL keeps the values it has read.
            let stored = URL(fileURLWithPath: directory.path, isDirectory: true)
            XCTAssertEqual(try stored.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup, true)
        }
    }

    func testStartFailureMessagesDistinguishBackgroundRefusalFromBusyMicrophone() {
        let busy = "Another app or a call is using the microphone. Try again afterwards."
        let refused = "iOS did not allow the microphone from the Lock Screen. Open the app and start there."
        for (code, message) in [
            (AVAudioSession.ErrorCode.cannotInterruptOthers, refused),
            (.cannotStartRecording, refused),
            (.insufficientPriority, busy),
            (.isBusy, busy),
        ] {
            let error = NSError(domain: NSOSStatusErrorDomain, code: Int(code.rawValue))
            let failure = AudioRecorderError.startFailure(error, origin: .intent)
            XCTAssertEqual(failure.localizedDescription, message)
            XCTAssertEqual(String(localized: failure.localizedStringResource), message)
            let otherDomain = NSError(domain: "TestError", code: Int(code.rawValue))
            XCTAssertEqual(AudioRecorderError.startFailure(otherDomain, origin: .intent), .failedToStart)
        }
        XCTAssertEqual(AudioRecorderError.startFailure(NSError(domain: NSOSStatusErrorDomain, code: -1), origin: .intent), .failedToStart)
    }
}
