import AVFoundation
import Combine
import Foundation

enum AudioPlayerError: Error, LocalizedError {
    case failedToStart

    var errorDescription: String? {
        switch self {
        case .failedToStart:
            return "Unable to play the test clip."
        }
    }
}

@MainActor
protocol AudioPlaying: AnyObject {
    func startPlaying(
        url: URL,
        onFinish: @escaping @MainActor (Bool) -> Void
    ) throws
    func stopPlaying(deactivateSession: Bool)
}

extension AudioPlaying {
    func stopPlaying() {
        stopPlaying(deactivateSession: true)
    }
}

@MainActor
final class AudioClipPlayer: NSObject, AudioPlaying {
    private var player: AVAudioPlayer?
    private var onFinish: (@MainActor (Bool) -> Void)?
    private var isSessionActive = false

    func startPlaying(
        url: URL,
        onFinish: @escaping @MainActor (Bool) -> Void
    ) throws {
        stopPlaying()

        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playback, mode: .default)
        try session.setActive(true)
        isSessionActive = true

        do {
            let newPlayer = try AVAudioPlayer(contentsOf: url)
            newPlayer.delegate = self
            guard newPlayer.prepareToPlay(), newPlayer.play() else {
                deactivateSession()
                throw AudioPlayerError.failedToStart
            }
            self.player = newPlayer
            self.onFinish = onFinish
        } catch {
            deactivateSession()
            throw error
        }
    }

    func stopPlaying(deactivateSession shouldDeactivate: Bool) {
        player?.delegate = nil
        player?.stop()
        player = nil
        onFinish = nil
        if shouldDeactivate {
            deactivateSession()
        } else {
            isSessionActive = false
        }
    }

    private func handleFinished(successfully: Bool) {
        guard player != nil else { return }
        player?.delegate = nil
        player = nil
        let callback = onFinish
        onFinish = nil
        deactivateSession()
        callback?(successfully)
    }

    private func deactivateSession() {
        guard isSessionActive else { return }
        isSessionActive = false
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }
}

extension AudioClipPlayer: AVAudioPlayerDelegate {
    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        Task { @MainActor [weak self] in
            self?.handleFinished(successfully: flag)
        }
    }

    nonisolated func audioPlayerDecodeErrorDidOccur(_ player: AVAudioPlayer, error: Error?) {
        Task { @MainActor [weak self] in
            self?.handleFinished(successfully: false)
        }
    }
}

/// Manages the offline microphone test: records locally with the real microphone
/// and `SilenceDetector`, publishes live level and duration, and plays back the clip.
@MainActor
final class OfflineMicTestController: ObservableObject {
    nonisolated static let clipsDirectory = FileManager.default.temporaryDirectory
        .appendingPathComponent("VoiceForTerminalMicTest", isDirectory: true)
    nonisolated static let microphonePermissionDeniedMessage = "Microphone permission is required. Enable it in iOS Settings."

    @Published private(set) var isRecording: Bool = false {
        didSet {
            idleTimerController.isIdleTimerDisabled = isRecording
        }
    }
    @Published private(set) var isPlaying: Bool = false
    @Published private(set) var normalizedLevel: Double = 0
    @Published private(set) var powerDB: Float = -160
    @Published private(set) var duration: TimeInterval = 0
    @Published private(set) var recordedClipURL: URL?
    @Published private(set) var statusMessage: String?
    @Published private(set) var errorMessage: String?

    let silenceThresholdDB: Float

    var isSpeechLevel: Bool {
        isRecording && powerDB > silenceThresholdDB
    }

    private let recorder: MeteredAudioRecording
    private let player: AudioPlaying
    private let requestPermission: @MainActor () async -> Bool
    private let fileManager: FileManager
    private let clipsDirectory: URL
    private let idleTimerController: IdleTimerControlling
    private var isStarting = false
    nonisolated(unsafe) private var interruptionObserver: NSObjectProtocol?

    init(
        recorder: MeteredAudioRecording? = nil,
        player: AudioPlaying? = nil,
        silenceThresholdDB: Float = SilenceDetector.defaultSilenceThresholdDB,
        requestPermission: (@MainActor () async -> Bool)? = nil,
        fileManager: FileManager = .default,
        clipsDirectory: URL = OfflineMicTestController.clipsDirectory,
        observeAudioInterruptions: Bool = true,
        idleTimerController: IdleTimerControlling? = nil
    ) {
        self.silenceThresholdDB = silenceThresholdDB
        self.recorder = recorder ?? AudioRecorder(
            silenceDetector: SilenceDetector(silenceThresholdDB: silenceThresholdDB),
            recordingsDirectory: clipsDirectory,
            filePrefix: "mictest"
        )
        self.player = player ?? AudioClipPlayer()
        self.requestPermission = requestPermission ?? Self.defaultRequestPermission
        self.fileManager = fileManager
        self.clipsDirectory = clipsDirectory
        self.idleTimerController = idleTimerController ?? ApplicationIdleTimerController()
        removeClips()

        if observeAudioInterruptions {
            interruptionObserver = NotificationCenter.default.addObserver(
                forName: AVAudioSession.interruptionNotification,
                object: AVAudioSession.sharedInstance(),
                queue: .main
            ) { [weak self] notification in
                guard let info = notification.userInfo,
                      let typeValue = info[AVAudioSessionInterruptionTypeKey] as? UInt,
                      let type = AVAudioSession.InterruptionType(rawValue: typeValue),
                      type == .began
                else {
                    return
                }
                Task { @MainActor [weak self] in
                    self?.handleAudioInterruption()
                }
            }
        }
    }

    deinit {
        if let interruptionObserver {
            NotificationCenter.default.removeObserver(interruptionObserver)
        }
    }

    /// Maps an `AVAudioRecorder` average power reading (in dBFS) into `0.0...1.0`.
    static func normalizedLevel(powerDB: Float, minDB: Float = -60.0) -> Double {
        guard powerDB.isFinite, minDB.isFinite, minDB < 0 else { return 0.0 }
        if powerDB <= minDB { return 0.0 }
        if powerDB >= 0.0 { return 1.0 }
        return Double((powerDB - minDB) / (0.0 - minDB))
    }

    /// Formats elapsed or clip duration as `m:ss.t` (for example `0:04.2`).
    static func formattedDuration(_ duration: TimeInterval) -> String {
        let clamped = duration.isFinite ? max(0, duration) : 0
        let tenthsTotal = Int((clamped * 10).rounded(.down))
        let tenths = tenthsTotal % 10
        let totalSeconds = tenthsTotal / 10
        let minutes = totalSeconds / 60
        let seconds = totalSeconds % 60
        return String(format: "%d:%02d.%d", minutes, seconds, tenths)
    }

    func toggleRecording() async {
        if isRecording {
            stopRecording()
        } else {
            await startRecording()
        }
    }

    func startRecording() async {
        guard !isStarting, !isRecording else { return }

        stopPlayback()
        errorMessage = nil
        statusMessage = nil

        isStarting = true
        defer { isStarting = false }

        guard await requestPermission() else {
            errorMessage = Self.microphonePermissionDeniedMessage
            return
        }

        removeClips()
        normalizedLevel = 0
        powerDB = -160
        duration = 0
        isRecording = true

        do {
            _ = try recorder.startRecording(
                onMeter: { [weak self] powerDB, elapsed in
                    guard let self, self.isRecording else { return }
                    self.powerDB = powerDB
                    self.normalizedLevel = Self.normalizedLevel(powerDB: powerDB)
                    self.duration = max(0, elapsed)
                },
                onAutoStop: { [weak self] reason in
                    self?.handleAutoStop(reason: reason)
                }
            )
        } catch {
            isRecording = false
            normalizedLevel = 0
            powerDB = -160
            recorder.cancelRecording()
            errorMessage = AudioRecorderError.startFailure(error, origin: .app).localizedDescription
        }
    }

    func stopRecording() {
        guard isRecording else { return }
        duration = max(duration, recorder.currentDuration)
        isRecording = false
        normalizedLevel = 0
        powerDB = -160

        let url = recorder.stopRecording()
        recordedClipURL = url
        statusMessage = url != nil ? "Test clip saved locally. Tap Play to listen." : nil
    }

    func togglePlayback() {
        if isPlaying {
            stopPlayback()
        } else {
            startPlayback()
        }
    }

    func startPlayback() {
        guard !isRecording, !isPlaying, let url = recordedClipURL else { return }
        errorMessage = nil

        guard fileManager.fileExists(atPath: url.path) else {
            recordedClipURL = nil
            errorMessage = "Test clip is no longer available."
            return
        }

        isPlaying = true
        do {
            try player.startPlaying(url: url) { [weak self] success in
                guard let self else { return }
                self.isPlaying = false
                if !success {
                    self.errorMessage = AudioPlayerError.failedToStart.localizedDescription
                }
            }
        } catch {
            isPlaying = false
            errorMessage = error.localizedDescription
        }
    }

    func stopPlayback(deactivateAudioSession: Bool = true) {
        guard isPlaying else { return }
        player.stopPlaying(deactivateSession: deactivateAudioSession)
        isPlaying = false
    }

    func discardClip() {
        stopAll()
        removeClips()
        duration = 0
        statusMessage = nil
        errorMessage = nil
    }

    func stopAll(deactivateAudioSession: Bool = true) {
        if isRecording {
            recorder.cancelRecording(deactivateSession: deactivateAudioSession)
            isRecording = false
            normalizedLevel = 0
            powerDB = -160
            statusMessage = "Mic test stopped. The recording was deleted."
        }
        stopPlayback(deactivateAudioSession: deactivateAudioSession)
    }

    private func handleAutoStop(reason: SilenceDetector.StopReason) {
        guard isRecording else { return }
        duration = max(duration, recorder.currentDuration)
        isRecording = false
        normalizedLevel = 0
        powerDB = -160

        switch reason {
        case .noSpeechTimeout:
            recorder.cancelRecording()
            recordedClipURL = nil
            statusMessage = "No speech detected (auto-stopped after 8s)."
        case .silenceAfterSpeech:
            let url = recorder.stopRecording()
            recordedClipURL = url
            statusMessage = url != nil ? "Auto-stopped after silence. Tap Play to listen." : nil
        case .interrupted:
            recordedClipURL = recorder.stopRecording()
            statusMessage = "Mic test interrupted."
        case .maxDurationReached:
            let url = recorder.stopRecording()
            recordedClipURL = url
            statusMessage = url != nil ? "Reached 5-minute limit. Tap Play to listen." : nil
        }
    }

    private func handleAudioInterruption() {
        if isRecording {
            stopRecording()
        } else if isPlaying {
            stopPlayback()
        }
    }

    private func removeClips() {
        let clips = (try? fileManager.contentsOfDirectory(at: clipsDirectory, includingPropertiesForKeys: nil)) ?? []
        for clip in clips {
            try? fileManager.removeItem(at: clip)
        }
        recordedClipURL = nil
    }

    private static func defaultRequestPermission() async -> Bool {
        switch AVAudioApplication.shared.recordPermission {
        case .granted:
            return true
        case .undetermined:
            return await AVAudioApplication.requestRecordPermission()
        case .denied:
            return false
        @unknown default:
            return false
        }
    }
}
