import AVFoundation
import Foundation
import UIKit

enum VoiceBridgeError: Error, LocalizedError {
    case liveActivitiesDisabled
    case microphonePermissionRequired
    case notConfigured

    var errorDescription: String? {
        switch self {
        case .liveActivitiesDisabled:
            return "Enable Live Activities for VoiceBridge in iOS Settings."
        case .microphonePermissionRequired:
            return "Open VoiceBridge once to grant microphone permission."
        case .notConfigured:
            return "Open VoiceBridge to set your laptop URL and token."
        }
    }
}

/// Coordinates lock-screen recording, silence auto-stop, Live Activity updates,
/// and Tailscale upload with failed-recording retention.
@MainActor
final class DictationCoordinator: ObservableObject {
    static let shared: DictationCoordinator = makeShared()

    private static func makeShared() -> DictationCoordinator {
        #if DEBUG
        if let debugConfig = DebugLaunchConfiguration.current {
            debugConfig.applySettings(to: .shared)
            let client = DictationClient(
                dictateTimeout: debugConfig.requestTimeout ?? DictationClient.defaultDictateTimeout
            )
            if let clipURL = debugConfig.sampleClipURL {
                return DictationCoordinator(
                    settingsStore: .shared,
                    client: client,
                    recorder: SampleClipAudioRecorder(
                        clipURL: clipURL,
                        autoStopDelay: debugConfig.autoStopDelay
                    )
                )
            }
            return DictationCoordinator(settingsStore: .shared, client: client)
        }
        #endif
        return DictationCoordinator()
    }

    @Published private(set) var isRecording: Bool = false
    @Published private(set) var isUploading: Bool = false
    @Published private(set) var pendingRecordingURL: URL?
    @Published private(set) var lastStatusMessage: String?

    private let settingsStore: SettingsStore
    private let client: DictationClient
    private let recorder: AudioRecording
    private let liveActivityManager: LiveActivityManager
    private var currentStartedAt: Date?
    private var isStarting = false
    private var uploadTask: Task<String, Error>?
    private var uploadBackgroundTaskID: UIBackgroundTaskIdentifier = .invalid
    nonisolated(unsafe) private var interruptionObserver: NSObjectProtocol?

    init(
        settingsStore: SettingsStore = .shared,
        client: DictationClient = DictationClient(),
        recorder: AudioRecording? = nil,
        liveActivityManager: LiveActivityManager? = nil
    ) {
        self.settingsStore = settingsStore
        self.client = client
        self.recorder = recorder ?? AudioRecorder()
        self.liveActivityManager = liveActivityManager ?? LiveActivityManager()

        if let stored = settingsStore.pendingRecordingURL,
           FileManager.default.fileExists(atPath: stored.path) {
            self.pendingRecordingURL = stored
        } else {
            settingsStore.pendingRecordingURL = nil
            self.pendingRecordingURL = nil
        }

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
                await self?.stopAndUpload()
            }
        }
    }

    deinit {
        if let interruptionObserver {
            NotificationCenter.default.removeObserver(interruptionObserver)
        }
    }

    func toggleDictation() async throws {
        if isRecording {
            await stopAndUpload()
        } else {
            try await startRecording()
        }
    }

    func startRecording() async throws {
        guard !isStarting, !isRecording, !isUploading else { return }

        // Gate before touching AVAudioSession: AudioRecordingIntent requires Live Activities.
        guard liveActivityManager.areActivitiesEnabled else {
            throw VoiceBridgeError.liveActivitiesDisabled
        }

        if recorder.requiresMicrophonePermission {
            guard AVAudioApplication.shared.recordPermission == .granted else {
                throw VoiceBridgeError.microphonePermissionRequired
            }
        }

        guard settingsStore.isConfigured else {
            throw VoiceBridgeError.notConfigured
        }

        isStarting = true
        defer { isStarting = false }

        let startedAt = Date()
        try await liveActivityManager.startListening(startedAt: startedAt)

        do {
            _ = try recorder.startRecording { [weak self] reason in
                Task { @MainActor [weak self] in
                    await self?.handleAutoStop(reason: reason)
                }
            }
            isRecording = true
            currentStartedAt = startedAt
            lastStatusMessage = nil
        } catch {
            recorder.cancelRecording()
            await liveActivityManager.finishFailed(
                startedAt: startedAt,
                message: error.localizedDescription
            )
            throw error
        }
    }

    func stopAndUpload() async {
        guard isRecording else { return }
        isRecording = false

        let startedAt = currentStartedAt ?? Date()
        currentStartedAt = nil

        // Keep the background process alive across audio session deactivation and HTTP upload.
        beginUploadBackgroundTask()
        defer { endUploadBackgroundTask() }

        guard let fileURL = recorder.stopRecording() else {
            await liveActivityManager.endImmediately()
            return
        }

        await uploadFile(fileURL, startedAt: startedAt, updateLiveActivity: true)
    }

    func retryPendingRecording() async {
        guard !isStarting, !isRecording, !isUploading, let fileURL = pendingRecordingURL else { return }
        guard FileManager.default.fileExists(atPath: fileURL.path) else {
            clearPendingRecordingReference()
            return
        }
        beginUploadBackgroundTask()
        defer { endUploadBackgroundTask() }
        await uploadFile(fileURL, startedAt: Date(), updateLiveActivity: false)
    }

    func discardPendingRecording() {
        if let fileURL = pendingRecordingURL {
            try? FileManager.default.removeItem(at: fileURL)
        }
        clearPendingRecordingReference()
        lastStatusMessage = nil
    }

    private func handleAutoStop(reason: SilenceDetector.StopReason) async {
        guard isRecording else { return }

        if reason == .noSpeechTimeout {
            isRecording = false
            let startedAt = currentStartedAt ?? Date()
            currentStartedAt = nil
            beginUploadBackgroundTask()
            defer { endUploadBackgroundTask() }
            recorder.cancelRecording()
            await liveActivityManager.finishFailed(
                startedAt: startedAt,
                message: "No speech detected."
            )
            return
        }

        await stopAndUpload()
    }

    private func uploadFile(_ fileURL: URL, startedAt: Date, updateLiveActivity: Bool) async {
        settingsStore.pendingRecordingURL = fileURL

        guard let baseURL = settingsStore.resolvedBaseURL else {
            keepFailedRecording(fileURL)
            let message = DictationClientError.invalidBaseURL.localizedDescription
            lastStatusMessage = message
            if updateLiveActivity {
                await liveActivityManager.finishFailed(startedAt: startedAt, message: message)
            }
            return
        }

        let token = settingsStore.loadToken()
        isUploading = true
        defer { isUploading = false }

        let request = Task {
            try await client.uploadRecording(at: fileURL, baseURL: baseURL, token: token)
        }
        uploadTask = request
        defer { uploadTask = nil }

        if updateLiveActivity {
            await liveActivityManager.updateUploading(startedAt: startedAt)
        }

        do {
            let transcript = try await request.value
            if pendingRecordingURL == fileURL {
                pendingRecordingURL = nil
            }
            settingsStore.pendingRecordingURL = pendingRecordingURL
            lastStatusMessage = transcript.isEmpty ? "Sent." : "Sent: \(transcript)"
            if updateLiveActivity {
                await liveActivityManager.finishSent(startedAt: startedAt, preview: transcript)
            }
        } catch {
            keepFailedRecording(fileURL)
            let message = error.localizedDescription
            lastStatusMessage = message
            if updateLiveActivity {
                await liveActivityManager.finishFailed(startedAt: startedAt, message: message)
            }
        }
    }

    private func keepFailedRecording(_ fileURL: URL) {
        if let previous = pendingRecordingURL, previous != fileURL {
            try? FileManager.default.removeItem(at: previous)
        }
        settingsStore.pendingRecordingURL = fileURL
        pendingRecordingURL = fileURL
    }

    private func clearPendingRecordingReference() {
        settingsStore.pendingRecordingURL = nil
        pendingRecordingURL = nil
    }

    private func beginUploadBackgroundTask() {
        endUploadBackgroundTask()
        uploadBackgroundTaskID = UIApplication.shared.beginBackgroundTask(withName: "VoiceBridgeUpload") { [weak self] in
            MainActor.assumeIsolated {
                self?.uploadTask?.cancel()
                self?.endUploadBackgroundTask()
            }
        }
    }

    private func endUploadBackgroundTask() {
        if uploadBackgroundTaskID != .invalid {
            UIApplication.shared.endBackgroundTask(uploadBackgroundTaskID)
            uploadBackgroundTaskID = .invalid
        }
    }
}
