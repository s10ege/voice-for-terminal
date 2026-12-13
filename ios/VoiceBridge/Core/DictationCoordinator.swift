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
/// and Tailscale upload with single retry and failed-recording retention.
@MainActor
final class DictationCoordinator: ObservableObject {
    static let shared = DictationCoordinator()

    @Published private(set) var isRecording: Bool = false
    @Published private(set) var isUploading: Bool = false
    @Published private(set) var pendingRecordingURL: URL?
    @Published private(set) var lastStatusMessage: String?

    private let settingsStore: SettingsStore
    private let client: DictationClient
    private let recorder: AudioRecorder
    private let liveActivityManager: LiveActivityManager
    private var currentStartedAt: Date?
    private var uploadBackgroundTaskID: UIBackgroundTaskIdentifier = .invalid
    nonisolated(unsafe) private var interruptionObserver: NSObjectProtocol?

    init(
        settingsStore: SettingsStore = .shared,
        client: DictationClient = DictationClient(),
        recorder: AudioRecorder? = nil,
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
        guard !isUploading else { return }

        // Gate before touching AVAudioSession: AudioRecordingIntent requires Live Activities.
        guard liveActivityManager.areActivitiesEnabled else {
            throw VoiceBridgeError.liveActivitiesDisabled
        }

        guard AVAudioApplication.shared.recordPermission == .granted else {
            throw VoiceBridgeError.microphonePermissionRequired
        }

        guard settingsStore.isConfigured else {
            throw VoiceBridgeError.notConfigured
        }

        let startedAt = Date()
        try await liveActivityManager.startListening(startedAt: startedAt)

        // Confirm a Live Activity is active before opening the microphone.
        guard liveActivityManager.hasActiveActivity else {
            throw VoiceBridgeError.liveActivitiesDisabled
        }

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
        guard !isRecording, !isUploading, let fileURL = pendingRecordingURL else { return }
        guard FileManager.default.fileExists(atPath: fileURL.path) else {
            clearPendingRecordingReference()
            return
        }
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

        if updateLiveActivity {
            await liveActivityManager.updateUploading(startedAt: startedAt)
        }

        do {
            let transcript = try await client.uploadRecording(
                at: fileURL,
                baseURL: baseURL,
                token: token
            )
            if pendingRecordingURL == fileURL {
                clearPendingRecordingReference()
            }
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
            Task { @MainActor [weak self] in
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
