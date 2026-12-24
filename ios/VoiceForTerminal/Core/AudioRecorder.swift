import AVFoundation
import Foundation
import UIKit

/// What was known when a start failed, for the code in the app. The message never contains it.
struct RecordingStartFailure: Error {
    let underlying: Error
    /// Read before the start, because an in-app start stops other audio.
    let otherAudioWasPlaying: Bool
    let inputWasAvailable: Bool
    /// `record()` creates the file first and then starts the microphone.
    let fileWasCreated: Bool
}

enum AudioRecorderError: Error, LocalizedError, CustomLocalizedStringResourceConvertible {
    case failedToStart
    case microphoneBusy
    case backgroundStartNotAllowed
    /// `record()` said no to a start from outside the app. iOS gives no reason, so the text names none.
    case didNotStartOutsideApp

    /// `record()` only answers false. Every other failure comes with a number and is not tried again.
    static func isRefusedByRecorder(_ error: Error) -> Bool {
        if let failure = error as? RecordingStartFailure { return isRefusedByRecorder(failure.underlying) }
        return error as? AudioRecorderError == .failedToStart
    }

    static func startFailure(_ error: Error, origin: RecordingOrigin) -> AudioRecorderError {
        if let failure = error as? RecordingStartFailure { return startFailure(failure.underlying, origin: origin) }
        if origin == .intent, isRefusedByRecorder(error) { return .didNotStartOutsideApp }
        let system = error as NSError
        guard system.domain == NSOSStatusErrorDomain else { return .failedToStart }
        // Apple describes both codes as a start from the background: without and with mixing.
        let background: [AVAudioSession.ErrorCode] = [.cannotInterruptOthers, .cannotStartRecording]
        if origin == .intent, background.contains(where: { Int($0.rawValue) == system.code }) {
            return .backgroundStartNotAllowed
        }
        let busy: [AVAudioSession.ErrorCode] = [.insufficientPriority, .isBusy]
        if busy.contains(where: { Int($0.rawValue) == system.code }) {
            return .microphoneBusy
        }
        return .failedToStart
    }

    /// The system's error and what was known at the start, for a report. Shown only inside the app.
    /// `ios/README.md` explains the parts.
    static func reportCode(for error: Error, start: RecordingStartReport) -> String {
        let failure = error as? RecordingStartFailure
        var parts = [start.trigger.rawValue, start.appStateWord, "N\(start.appIsNew ? 1 : 0)"]
        if let failure {
            parts.append("P\(start.otherAudioWasPlaying ? 1 : 0)")
            parts.append("M\(failure.inputWasAvailable ? 1 : 0)")
            if isRefusedByRecorder(failure) { parts.append("F\(failure.fileWasCreated ? 1 : 0)") }
        }
        parts.append("T\(start.attempt)")
        return "\(systemCode(for: failure?.underlying ?? error)) \(parts.joined(separator: "-"))"
    }

    private static func systemCode(for error: Error) -> String {
        // AVAudioRecorder.record() only returns false, without a code.
        if error is AudioRecorderError { return "AVAudioRecorder" }
        let system = error as NSError
        let domain = system.domain == NSOSStatusErrorDomain ? "AVAudioSession" : system.domain
        return "\(domain) \(system.code)"
    }

    var errorDescription: String? { String(localized: localizedStringResource) }

    var localizedStringResource: LocalizedStringResource {
        switch self {
        case .backgroundStartNotAllowed:
            return "iOS did not allow the microphone from the Lock Screen. Open the app and start there."
        case .microphoneBusy:
            return "Another app or a call is using the microphone. Try again afterwards."
        case .failedToStart:
            return "Unable to start microphone recording. End calls, close other apps that use the microphone and try again."
        case .didNotStartOutsideApp:
            return "The microphone did not start. Open the app and start there."
        }
    }
}

/// The session operations used by capture, injectable without a physical microphone.
@MainActor
protocol RecordingAudioSession: AnyObject {
    var isOtherAudioPlaying: Bool { get }
    var isInputAvailable: Bool { get }
    func setCategory(_ category: AVAudioSession.Category, mode: AVAudioSession.Mode, options: AVAudioSession.CategoryOptions) throws
    func setActive(_ active: Bool, options: AVAudioSession.SetActiveOptions) throws
}

extension AVAudioSession: RecordingAudioSession {}

/// The recorder operations used by capture, including a refused record() start.
@MainActor
protocol AudioCapturing: AnyObject {
    var currentTime: TimeInterval { get }
    var isRecording: Bool { get }
    var isMeteringEnabled: Bool { get set }
    func record() -> Bool
    func stop()
    func updateMeters()
    func averagePower(forChannel channelNumber: Int) -> Float
}

extension AVAudioRecorder: AudioCapturing {}

/// The caller supplies the origin; background state does not determine session policy.
enum RecordingOrigin: Sendable {
    case app
    case intent
}

/// Where a start came from. The raw value is part of the code in the app.
enum DictationTrigger: String, Sendable {
    /// The button in the app.
    case app
    /// `voice-for-terminal://dictate`, for example from a notification.
    case link
    /// `ToggleDictationIntent`: Lock Screen control, Control Center, Action Button, Shortcuts or Siri.
    /// iOS does not tell the app which of them it was.
    case control
    /// The button in the round widget.
    case widget
    /// The round widget, when iOS opened the app instead of running its button.
    case widgetLink = "widgetlink"

    var origin: RecordingOrigin {
        switch self {
        case .control, .widget: return .intent
        case .app, .link, .widgetLink: return .app
        }
    }
}

/// The parts of the code in the app that the recorder does not know.
struct RecordingStartReport {
    let trigger: DictationTrigger
    let appState: UIApplication.State
    /// iOS launched the app at most a few seconds before, so it was not waiting in the background.
    let appIsNew: Bool
    let attempt: Int
    /// In any of the tries.
    let otherAudioWasPlaying: Bool

    var appStateWord: String {
        switch appState {
        case .active: return "front"
        case .inactive: return "between"
        case .background: return "back"
        @unknown default: return "unknown"
        }
    }
}

/// Abstraction over audio capture so Debug UI tests can feed a bundled sample clip
/// through `DictationCoordinator` without touching Release builds.
@MainActor
protocol AudioRecording: AnyObject {
    var requiresMicrophonePermission: Bool { get }
    func startRecording(
        origin: RecordingOrigin,
        onAutoStop: @escaping @MainActor (SilenceDetector.StopReason) -> Void
    ) throws -> URL
    func stopRecording() -> URL?
    func cancelRecording()
}

/// Audio capture interface that also reports live power levels and elapsed duration.
@MainActor
protocol MeteredAudioRecording: AnyObject {
    var currentDuration: TimeInterval { get }
    func startRecording(
        onMeter: @escaping @MainActor (_ powerDB: Float, _ duration: TimeInterval) -> Void,
        onAutoStop: @escaping @MainActor (SilenceDetector.StopReason) -> Void
    ) throws -> URL
    func stopRecording(deactivateSession: Bool) -> URL?
    func cancelRecording(deactivateSession: Bool)
}

extension MeteredAudioRecording {
    func stopRecording() -> URL? {
        stopRecording(deactivateSession: true)
    }

    func cancelRecording() {
        cancelRecording(deactivateSession: true)
    }
}

/// Records mono 16 kHz AAC (.m4a) audio and feeds live power levels into `SilenceDetector`.
@MainActor
final class AudioRecorder: AudioRecording, MeteredAudioRecording {
    var requiresMicrophonePermission: Bool { true }
    var currentDuration: TimeInterval { recorder?.currentTime ?? 0 }
    static let recordingSettings: [String: Any] = [
        AVFormatIDKey: Int(kAudioFormatMPEG4AAC),
        AVSampleRateKey: 16_000,
        AVNumberOfChannelsKey: 1,
        AVEncoderAudioQualityKey: AVAudioQuality.high.rawValue,
        AVEncoderBitRateKey: 32_000,
    ]

    nonisolated static let recordingsDirectory = URL.applicationSupportDirectory
        .appendingPathComponent("VoiceForTerminal/Recordings", isDirectory: true)

    private let recordingsDirectory: URL
    private let filePrefix: String
    private let session: RecordingAudioSession
    private let makeRecorder: @MainActor (URL, [String: Any]) throws -> AudioCapturing
    private var recorder: AudioCapturing?
    private var meterTimer: Timer?
    private var silenceDetector: SilenceDetector
    private var onMeter: (@MainActor (_ powerDB: Float, _ duration: TimeInterval) -> Void)?
    private var onAutoStop: (@MainActor (SilenceDetector.StopReason) -> Void)?
    private var activeFileURL: URL?

    init(
        silenceDetector: SilenceDetector = SilenceDetector(),
        recordingsDirectory: URL = AudioRecorder.recordingsDirectory,
        filePrefix: String = "dictation",
        session: RecordingAudioSession? = nil,
        makeRecorder: (@MainActor (URL, [String: Any]) throws -> AudioCapturing)? = nil
    ) {
        self.silenceDetector = silenceDetector
        self.recordingsDirectory = recordingsDirectory
        self.filePrefix = filePrefix
        self.session = session ?? AVAudioSession.sharedInstance()
        self.makeRecorder = makeRecorder ?? { try AVAudioRecorder(url: $0, settings: $1) }
    }

    func startRecording(
        origin: RecordingOrigin = .app,
        onAutoStop: @escaping @MainActor (SilenceDetector.StopReason) -> Void
    ) throws -> URL {
        try startRecording(origin: origin, onMeter: { _, _ in }, onAutoStop: onAutoStop)
    }

    func startRecording(
        onMeter: @escaping @MainActor (_ powerDB: Float, _ duration: TimeInterval) -> Void,
        onAutoStop: @escaping @MainActor (SilenceDetector.StopReason) -> Void
    ) throws -> URL {
        try startRecording(origin: .app, onMeter: onMeter, onAutoStop: onAutoStop)
    }

    private func startRecording(
        origin: RecordingOrigin,
        onMeter: @escaping @MainActor (_ powerDB: Float, _ duration: TimeInterval) -> Void,
        onAutoStop: @escaping @MainActor (SilenceDetector.StopReason) -> Void
    ) throws -> URL {
        var attemptedFileURL: URL?
        let otherAudioWasPlaying = session.isOtherAudioPlaying
        do {
            let directory = try prepareRecordingsDirectory()
            let fileURL = directory.appendingPathComponent("\(filePrefix)-\(UUID().uuidString).m4a")
            attemptedFileURL = fileURL

            if origin == .intent {
                // Bluetooth headphones stay an output for other apps; their microphone is not used.
                try session.setCategory(.playAndRecord, mode: .default, options: [.mixWithOthers, .allowBluetoothA2DP])
            } else {
                try session.setCategory(.record, mode: .default, options: [])
            }
            try session.setActive(true, options: [])

            let newRecorder = try makeRecorder(fileURL, Self.recordingSettings)
            newRecorder.isMeteringEnabled = true
            guard newRecorder.record() else {
                throw AudioRecorderError.failedToStart
            }

            try? FileManager.default.setAttributes(
                [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication],
                ofItemAtPath: fileURL.path
            )

            silenceDetector.reset()
            self.recorder = newRecorder
            self.activeFileURL = fileURL
            self.onMeter = onMeter
            self.onAutoStop = onAutoStop

            let timer = Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { [weak self] _ in
                Task { @MainActor [weak self] in
                    self?.pollMeter()
                }
            }
            RunLoop.main.add(timer, forMode: .common)
            self.meterTimer = timer

            return fileURL
        } catch {
            // Before the cleanup, which changes both answers.
            let failure = RecordingStartFailure(
                underlying: error,
                otherAudioWasPlaying: otherAudioWasPlaying,
                inputWasAvailable: session.isInputAvailable,
                fileWasCreated: attemptedFileURL.map { FileManager.default.fileExists(atPath: $0.path) } ?? false
            )
            deactivateSession()
            if let attemptedFileURL {
                try? FileManager.default.removeItem(at: attemptedFileURL)
            }
            throw failure
        }
    }

    func stopRecording() -> URL? {
        stopRecording(deactivateSession: true)
    }

    func stopRecording(deactivateSession shouldDeactivate: Bool) -> URL? {
        meterTimer?.invalidate()
        meterTimer = nil
        onMeter = nil
        onAutoStop = nil

        let url = activeFileURL
        recorder?.stop()
        recorder = nil
        activeFileURL = nil

        if shouldDeactivate {
            deactivateSession()
        }
        return url
    }

    func cancelRecording() {
        cancelRecording(deactivateSession: true)
    }

    func cancelRecording(deactivateSession shouldDeactivate: Bool) {
        let url = stopRecording(deactivateSession: shouldDeactivate)
        if let url {
            try? FileManager.default.removeItem(at: url)
        }
    }

    private func pollMeter() {
        guard let recorder else { return }
        guard recorder.isRecording else {
            autoStop(.interrupted)
            return
        }
        recorder.updateMeters()
        let power = recorder.averagePower(forChannel: 0)
        let timestamp = recorder.currentTime
        onMeter?(power, timestamp)

        if case .stop(let reason) = silenceDetector.processSample(powerDB: power, at: timestamp) {
            autoStop(reason)
        }
    }

    private func autoStop(_ reason: SilenceDetector.StopReason) {
        meterTimer?.invalidate()
        meterTimer = nil
        onMeter = nil
        let callback = onAutoStop
        onAutoStop = nil
        callback?(reason)
    }

    private func deactivateSession() {
        try? session.setActive(false, options: .notifyOthersOnDeactivation)
    }

    private func prepareRecordingsDirectory() throws -> URL {
        var directory = recordingsDirectory
        if !FileManager.default.fileExists(atPath: directory.path) {
            try FileManager.default.createDirectory(
                at: directory,
                withIntermediateDirectories: true,
                attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication]
            )
        }
        // Set every time: the folder of an earlier version does not have it.
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try? directory.setResourceValues(values)
        return directory
    }
}
