#if DEBUG
import Foundation

/// Environment overrides used only in Debug builds, enabled when
/// `VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH` is set (iOS Simulator UI tests driving a bundled sample clip).
struct DebugLaunchConfiguration: Equatable {
    static let baseURLEnvKey = "VOICE_FOR_TERMINAL_TEST_BASE_URL"
    static let tokenEnvKey = "VOICE_FOR_TERMINAL_TEST_TOKEN"
    static let sampleClipPathEnvKey = "VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH"
    static let requestTimeoutEnvKey = "VOICE_FOR_TERMINAL_TEST_TIMEOUT"
    static let transcriptEnvKey = "VOICE_FOR_TERMINAL_TEST_TRANSCRIPT"

    let baseURL: String?
    let token: String?
    let sampleClipURL: URL
    let requestTimeout: TimeInterval?
    /// Pairs a made-up Receiver that answers every Clip with this text, without any network (App Store pictures).
    let transcript: String?

    static var current: DebugLaunchConfiguration? {
        DebugLaunchConfiguration(environment: ProcessInfo.processInfo.environment)
    }

    init?(environment: [String: String]) {
        guard let clipPath = environment[Self.sampleClipPathEnvKey]?
            .trimmingCharacters(in: .whitespacesAndNewlines),
            !clipPath.isEmpty
        else {
            return nil
        }

        let rawBaseURL = environment[Self.baseURLEnvKey]?.trimmingCharacters(in: .whitespacesAndNewlines)
        let rawToken = environment[Self.tokenEnvKey]?.trimmingCharacters(in: .whitespacesAndNewlines)

        self.baseURL = (rawBaseURL?.isEmpty == false) ? rawBaseURL : nil
        self.token = (rawToken?.isEmpty == false) ? rawToken : nil
        self.sampleClipURL = URL(fileURLWithPath: clipPath)
        self.requestTimeout = environment[Self.requestTimeoutEnvKey]
            .flatMap(Double.init)
            .flatMap { ($0 >= 5.0 && $0 <= DictationClient.maxDictateTimeout) ? $0 : nil }
        let rawTranscript = environment[Self.transcriptEnvKey]?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.transcript = (rawTranscript?.isEmpty == false) ? rawTranscript : nil
    }

    func applySettings(to store: SettingsStore) {
        store.unsentClips = []
        if let baseURL {
            store.baseURLString = baseURL
        }
        if let token {
            try? store.saveToken(token)
        }
        if transcript != nil {
            store.baseURLString = ""
            store.localReceiver = LocalReceiver(
                host: "example-host.local",
                port: 8766,
                fingerprint: String(repeating: "ab", count: 32)
            )
        }
    }

    func makeClient() -> DictationClient {
        guard let transcript else {
            return DictationClient(dictateTimeout: requestTimeout)
        }
        return DictationClient(pinnedTransport: { _ in CannedReceiverTransport(transcript: transcript) })
    }

    /// With a canned Transcript the test ends the Dictation itself, so it can look at the listening state.
    @MainActor
    func makeRecorder() -> SampleClipAudioRecorder {
        guard transcript != nil else {
            return SampleClipAudioRecorder(clipURL: sampleClipURL)
        }
        return SampleClipAudioRecorder(clipURL: sampleClipURL, autoStopDelay: 300)
    }
}

/// Answers like a Receiver that is always ready, without opening a connection.
struct CannedReceiverTransport: HTTPTransport {
    let transcript: String

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        guard let url = request.url,
              let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)
        else {
            throw URLError(.badURL)
        }
        let body: [String: Any] = url.lastPathComponent == "health" ? ["ok": true] : ["text": transcript]
        return (try JSONSerialization.data(withJSONObject: body), response)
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
    static let defaultAutoStopDelay: TimeInterval = 2.0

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
        autoStopDelay: TimeInterval = SampleClipAudioRecorder.defaultAutoStopDelay,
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

extension DebugLaunchConfiguration {
    static let unpairedEnvKey = "VOICE_FOR_TERMINAL_TEST_UNPAIRED"
    static let pairingCodeEnvKey = "VOICE_FOR_TERMINAL_TEST_PAIRING_CODE"

    /// The text of a Pairing QR code to use instead of opening the camera, which the Simulator does not have.
    static func scannedPairingCode(
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> String? {
        environment[pairingCodeEnvKey]
    }

    /// Lets a simulator UI test start from a fresh, unpaired app even when an earlier test paired one.
    static func resetPairingIfRequested(
        environment: [String: String] = ProcessInfo.processInfo.environment,
        store: SettingsStore = .shared
    ) {
        guard environment[unpairedEnvKey] == "1" else { return }
        store.localReceiver = nil
        store.baseURLString = ""
        try? store.saveToken("")
    }
}
#endif
