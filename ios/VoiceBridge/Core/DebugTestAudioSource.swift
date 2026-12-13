#if DEBUG
import Foundation

/// Launch arguments and environment overrides used only in Debug builds
/// (for example, iOS Simulator UI tests driving a bundled sample clip).
struct DebugLaunchConfiguration: Equatable {
    static let useSampleClipArgument = "--use-sample-clip"
    static let baseURLEnvKey = "VOICEBRIDGE_TEST_BASE_URL"
    static let tokenEnvKey = "VOICEBRIDGE_TEST_TOKEN"
    static let sampleClipPathEnvKey = "VOICEBRIDGE_SAMPLE_CLIP_PATH"
    static let sampleClipDelayEnvKey = "VOICEBRIDGE_SAMPLE_CLIP_DELAY"
    static let requestTimeoutEnvKey = "VOICEBRIDGE_TEST_TIMEOUT"
    static let defaultAutoStopDelay: TimeInterval = 1.8

    let baseURL: String?
    let token: String?
    let sampleClipURL: URL?
    let autoStopDelay: TimeInterval
    let requestTimeout: TimeInterval?

    static var current: DebugLaunchConfiguration? {
        DebugLaunchConfiguration(
            arguments: ProcessInfo.processInfo.arguments,
            environment: ProcessInfo.processInfo.environment
        )
    }

    init?(arguments: [String], environment: [String: String]) {
        let wantsSampleClip = arguments.contains(Self.useSampleClipArgument)
        let rawBaseURL = environment[Self.baseURLEnvKey]?.trimmingCharacters(in: .whitespacesAndNewlines)
        let rawToken = environment[Self.tokenEnvKey]?.trimmingCharacters(in: .whitespacesAndNewlines)
        let rawClipPath = environment[Self.sampleClipPathEnvKey]?.trimmingCharacters(in: .whitespacesAndNewlines)

        let baseURL = (rawBaseURL?.isEmpty == false) ? rawBaseURL : nil
        let token = (rawToken?.isEmpty == false) ? rawToken : nil
        let sampleClipURL = (rawClipPath?.isEmpty == false) ? URL(fileURLWithPath: rawClipPath!) : nil

        guard wantsSampleClip || baseURL != nil || token != nil || sampleClipURL != nil else {
            return nil
        }

        let parsedDelay = environment[Self.sampleClipDelayEnvKey]
            .flatMap(Double.init)
            .flatMap { ($0 >= 0.1 && $0 <= 30.0) ? $0 : nil }
        let parsedTimeout = environment[Self.requestTimeoutEnvKey]
            .flatMap(Double.init)
            .flatMap { ($0 >= 5.0 && $0 <= 120.0) ? $0 : nil }

        self.baseURL = baseURL
        self.token = token
        self.sampleClipURL = sampleClipURL
        self.autoStopDelay = parsedDelay ?? Self.defaultAutoStopDelay
        self.requestTimeout = parsedTimeout
    }

    func applySettings(to store: SettingsStore) {
        store.pendingRecordingURL = nil
        if let baseURL {
            store.baseURLString = baseURL
        }
        if let token {
            try? store.saveToken(token)
        }
    }
}

enum SampleClipAudioRecorderError: Error, LocalizedError {
    case missingClip(String)

    var errorDescription: String? {
        switch self {
        case .missingClip(let path):
            return "Sample audio clip not found at \(path)."
        }
    }
}

/// Debug-only `AudioRecording` implementation that copies a bundled sample `.m4a` clip
/// into the recordings directory and triggers silence auto-stop after a brief listening window.
@MainActor
final class SampleClipAudioRecorder: AudioRecording {
    var requiresMicrophonePermission: Bool { false }

    private let clipURL: URL
    private let autoStopDelay: TimeInterval
    private let recordingsDirectory: URL
    private let fileManager: FileManager

    private var activeFileURL: URL?
    private var autoStopTimer: Timer?
    private var onAutoStop: (@MainActor (SilenceDetector.StopReason) -> Void)?

    init(
        clipURL: URL,
        autoStopDelay: TimeInterval = DebugLaunchConfiguration.defaultAutoStopDelay,
        recordingsDirectory: URL = AudioRecorder.recordingsDirectory,
        fileManager: FileManager = .default
    ) {
        self.clipURL = clipURL
        self.autoStopDelay = autoStopDelay
        self.recordingsDirectory = recordingsDirectory
        self.fileManager = fileManager
    }

    func startRecording(
        onAutoStop: @escaping @MainActor (SilenceDetector.StopReason) -> Void
    ) throws -> URL {
        guard fileManager.fileExists(atPath: clipURL.path) else {
            throw SampleClipAudioRecorderError.missingClip(clipURL.path)
        }

        if !fileManager.fileExists(atPath: recordingsDirectory.path) {
            try fileManager.createDirectory(
                at: recordingsDirectory,
                withIntermediateDirectories: true
            )
        }

        let destinationURL = recordingsDirectory.appendingPathComponent(
            "dictation-\(UUID().uuidString).m4a"
        )
        try fileManager.copyItem(at: clipURL, to: destinationURL)

        self.activeFileURL = destinationURL
        self.onAutoStop = onAutoStop

        let timer = Timer.scheduledTimer(withTimeInterval: autoStopDelay, repeats: false) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.fireAutoStop()
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        self.autoStopTimer = timer

        return destinationURL
    }

    func stopRecording() -> URL? {
        autoStopTimer?.invalidate()
        autoStopTimer = nil
        onAutoStop = nil

        let url = activeFileURL
        activeFileURL = nil
        return url
    }

    func cancelRecording() {
        if let url = stopRecording() {
            try? fileManager.removeItem(at: url)
        }
    }

    private func fireAutoStop() {
        autoStopTimer?.invalidate()
        autoStopTimer = nil
        let callback = onAutoStop
        onAutoStop = nil
        callback?(.silenceAfterSpeech)
    }
}
#endif
