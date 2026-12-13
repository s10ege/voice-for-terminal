import AVFoundation
import Foundation

enum AudioRecorderError: Error, LocalizedError {
    case directoryUnavailable
    case failedToStart

    var errorDescription: String? {
        switch self {
        case .directoryUnavailable:
            return "Unable to prepare recordings directory."
        case .failedToStart:
            return "Unable to start microphone recording."
        }
    }
}

/// Records mono 16 kHz AAC (.m4a) audio and feeds live power levels into `SilenceDetector`.
@MainActor
final class AudioRecorder {
    static let recordingSettings: [String: Any] = [
        AVFormatIDKey: Int(kAudioFormatMPEG4AAC),
        AVSampleRateKey: 16_000,
        AVNumberOfChannelsKey: 1,
        AVEncoderAudioQualityKey: AVAudioQuality.high.rawValue,
        AVEncoderBitRateKey: 32_000,
    ]

    private var recorder: AVAudioRecorder?
    private var meterTimer: Timer?
    private var silenceDetector: SilenceDetector
    private var onAutoStop: (@MainActor (SilenceDetector.StopReason) -> Void)?
    private var activeFileURL: URL?

    init(silenceDetector: SilenceDetector = SilenceDetector()) {
        self.silenceDetector = silenceDetector
    }

    var isRecording: Bool {
        recorder?.isRecording == true
    }

    func startRecording(
        onAutoStop: @escaping @MainActor (SilenceDetector.StopReason) -> Void
    ) throws -> URL {
        let directory = try recordingsDirectory()
        let fileURL = directory.appendingPathComponent("dictation-\(UUID().uuidString).m4a")

        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.record, mode: .default)
        try session.setActive(true)

        do {
            let newRecorder = try AVAudioRecorder(url: fileURL, settings: Self.recordingSettings)
            newRecorder.isMeteringEnabled = true
            guard newRecorder.record() else {
                deactivateSession()
                throw AudioRecorderError.failedToStart
            }

            try? FileManager.default.setAttributes(
                [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication],
                ofItemAtPath: fileURL.path
            )

            silenceDetector.reset()
            self.recorder = newRecorder
            self.activeFileURL = fileURL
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
            deactivateSession()
            try? FileManager.default.removeItem(at: fileURL)
            throw error
        }
    }

    func stopRecording() -> URL? {
        meterTimer?.invalidate()
        meterTimer = nil
        onAutoStop = nil

        let url = activeFileURL
        recorder?.stop()
        recorder = nil
        activeFileURL = nil

        deactivateSession()
        return url
    }

    func cancelRecording() {
        let url = stopRecording()
        if let url {
            try? FileManager.default.removeItem(at: url)
        }
    }

    private func pollMeter() {
        guard let recorder, recorder.isRecording else {
            return
        }
        recorder.updateMeters()
        let power = recorder.averagePower(forChannel: 0)
        let timestamp = recorder.currentTime

        if case .stop(let reason) = silenceDetector.processSample(powerDB: power, at: timestamp) {
            meterTimer?.invalidate()
            meterTimer = nil
            let callback = onAutoStop
            onAutoStop = nil
            callback?(reason)
        }
    }

    private func deactivateSession() {
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    private func recordingsDirectory() throws -> URL {
        guard let appSupport = FileManager.default.urls(
            for: .applicationSupportDirectory,
            in: .userDomainMask
        ).first else {
            throw AudioRecorderError.directoryUnavailable
        }
        let directory = appSupport.appendingPathComponent("VoiceBridge/Recordings", isDirectory: true)
        if !FileManager.default.fileExists(atPath: directory.path) {
            try FileManager.default.createDirectory(
                at: directory,
                withIntermediateDirectories: true,
                attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication]
            )
        }
        return directory
    }
}
