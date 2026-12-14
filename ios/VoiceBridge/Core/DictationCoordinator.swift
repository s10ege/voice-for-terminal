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
            return DictationCoordinator(
                settingsStore: .shared,
                client: DictationClient(
                    transport: URLSessionTransport(),
                    dictateTimeout: debugConfig.requestTimeout
                ),
                recorder: SampleClipAudioRecorder(clipURL: debugConfig.sampleClipURL)
            )
        }
        #endif
        return DictationCoordinator()
    }

    @Published private(set) var isRecording: Bool = false
    @Published private(set) var isUploading: Bool = false
    @Published private(set) var pendingRecordingURL: URL?
    @Published private(set) var lastStatusMessage: String?

    var requiresMicrophonePermission: Bool {
        recorder.requiresMicrophonePermission
    }

    private let settingsStore: SettingsStore
    private let client: DictationClient
    private let recorder: AudioRecording
    private let liveActivityManager: LiveActivityManaging
    private let idleTimerController: IdleTimerControlling
    private let backgroundUploadSession: BackgroundUploadSession?
    nonisolated(unsafe) private let notificationCenter: NotificationCenter
    private var currentStartedAt: Date?
    private var isStarting = false
    private var savedIdleTimerDisabled: Bool?
    private var uploadTask: Task<String, Error>?
    private var uploadBackgroundTaskID: UIBackgroundTaskIdentifier = .invalid
    nonisolated(unsafe) private var interruptionObserver: NSObjectProtocol?

    init(
        settingsStore: SettingsStore = .shared,
        client: DictationClient? = nil,
        recorder: AudioRecording? = nil,
        liveActivityManager: LiveActivityManaging? = nil,
        idleTimerController: IdleTimerControlling? = nil,
        backgroundUploadSession: BackgroundUploadSession? = nil,
        notificationCenter: NotificationCenter = .default
    ) {
        self.settingsStore = settingsStore
        if let client {
            self.client = client
            self.backgroundUploadSession = backgroundUploadSession
        } else {
            let uploadSession = backgroundUploadSession ?? BackgroundUploadSession.shared
            self.client = DictationClient(
                transport: BackgroundDictationTransport(backgroundSession: uploadSession)
            )
            self.backgroundUploadSession = uploadSession
        }
        self.recorder = recorder ?? AudioRecorder()
        self.liveActivityManager = liveActivityManager ?? LiveActivityManager()
        self.idleTimerController = idleTimerController ?? ApplicationIdleTimerController()
        self.notificationCenter = notificationCenter

        if let uploadSession = self.backgroundUploadSession {
            uploadSession.onRecoveredUpload = { [weak self] metadata, result in
                await self?.handleRecoveredBackgroundUpload(metadata: metadata, result: result)
            }
        }

        if let stored = settingsStore.pendingRecordingURL,
           FileManager.default.fileExists(atPath: stored.path) {
            self.pendingRecordingURL = stored
        } else {
            settingsStore.pendingRecordingURL = nil
            self.pendingRecordingURL = nil
        }

        interruptionObserver = notificationCenter.addObserver(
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
            notificationCenter.removeObserver(interruptionObserver)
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

        if Task.isCancelled {
            await liveActivityManager.endImmediately()
            throw CancellationError()
        }

        do {
            _ = try recorder.startRecording { [weak self] reason in
                Task { @MainActor [weak self] in
                    await self?.handleAutoStop(reason: reason)
                }
            }
            currentStartedAt = startedAt
            lastStatusMessage = nil
            setRecordingActive(true)
        } catch {
            setRecordingActive(false)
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
        setRecordingActive(false)

        let startedAt = currentStartedAt ?? Date()
        currentStartedAt = nil

        // Keep the background process alive across audio session deactivation and HTTP upload.
        beginUploadBackgroundTask()
        defer { endUploadBackgroundTask() }

        guard let fileURL = recorder.stopRecording() else {
            await liveActivityManager.endImmediately()
            return
        }

        let audioDuration = max(0, Date().timeIntervalSince(startedAt))
        await uploadFile(
            fileURL,
            startedAt: startedAt,
            audioDuration: audioDuration,
            updateLiveActivity: true
        )
    }

    func handleBackgroundURLSessionEvents(
        identifier: String,
        completionHandler: @escaping () -> Void
    ) {
        guard identifier == BackgroundUploadSession.sessionIdentifier,
              let uploadSession = backgroundUploadSession
        else {
            completionHandler()
            return
        }
        uploadSession.attachBackgroundCompletionHandler(completionHandler)
    }

    func cancelRecording() async {
        guard isRecording else { return }
        setRecordingActive(false)
        currentStartedAt = nil

        beginUploadBackgroundTask()
        defer { endUploadBackgroundTask() }

        recorder.cancelRecording()
        await liveActivityManager.endImmediately()
    }

    func retryPendingRecording() async {
        guard !isStarting, !isRecording, !isUploading, let fileURL = pendingRecordingURL else { return }
        guard FileManager.default.fileExists(atPath: fileURL.path) else {
            clearPendingRecordingReference()
            return
        }
        beginUploadBackgroundTask()
        defer { endUploadBackgroundTask() }
        await uploadFile(
            fileURL,
            startedAt: Date(),
            audioDuration: nil,
            updateLiveActivity: false
        )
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
            setRecordingActive(false)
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

    private func uploadFile(
        _ fileURL: URL,
        startedAt: Date,
        audioDuration: TimeInterval?,
        updateLiveActivity: Bool
    ) async {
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
        backgroundUploadSession?.beginPostUploadWork()
        defer { backgroundUploadSession?.endPostUploadWork() }

        let metadata = BackgroundUploadMetadata(
            fileName: fileURL.lastPathComponent,
            startedAt: startedAt,
            updateLiveActivity: updateLiveActivity
        )
        let request = Task {
            try await client.uploadRecording(
                at: fileURL,
                baseURL: baseURL,
                token: token,
                audioDuration: audioDuration,
                backgroundMetadata: metadata
            )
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
            // Clear before ending the Live Activity so the UI never shows "Sending" next to the result.
            isUploading = false
            if updateLiveActivity {
                await liveActivityManager.finishSent(startedAt: startedAt, preview: transcript)
            }
        } catch {
            keepFailedRecording(fileURL)
            let message = error.localizedDescription
            lastStatusMessage = message
            isUploading = false
            if updateLiveActivity {
                await liveActivityManager.finishFailed(startedAt: startedAt, message: message)
            }
        }
    }

    func handleRecoveredBackgroundUpload(
        metadata: BackgroundUploadMetadata,
        result: Result<(Data, URLResponse), Error>,
        fileManager: FileManager = .default
    ) async {
        let fileURL = settingsStore.recordingsDirectory.appendingPathComponent(metadata.fileName)
        do {
            let (data, response) = try result.get()
            let transcript = try DictationClient.mapDictateResponse(data: data, response: response)
            try? fileManager.removeItem(at: fileURL)
            if pendingRecordingURL?.lastPathComponent == metadata.fileName {
                pendingRecordingURL = nil
            }
            if settingsStore.pendingRecordingURL?.lastPathComponent == metadata.fileName {
                settingsStore.pendingRecordingURL = nil
            }
            lastStatusMessage = transcript.isEmpty ? "Sent." : "Sent: \(transcript)"
            isUploading = false
            if metadata.updateLiveActivity {
                await liveActivityManager.finishSent(startedAt: metadata.startedAt, preview: transcript)
            }
        } catch {
            let mappedError: Error = (error is DictationClientError)
                ? error
                : DictationClientError.networkError(error.localizedDescription)
            if fileManager.fileExists(atPath: fileURL.path) {
                keepFailedRecording(fileURL)
            }
            let message = mappedError.localizedDescription
            lastStatusMessage = message
            isUploading = false
            if metadata.updateLiveActivity {
                await liveActivityManager.finishFailed(startedAt: metadata.startedAt, message: message)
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

    private func setRecordingActive(_ active: Bool) {
        guard isRecording != active else { return }
        isRecording = active
        if active {
            acquireIdleTimerSuppression()
        } else {
            releaseIdleTimerSuppression()
        }
    }

    private func acquireIdleTimerSuppression() {
        guard savedIdleTimerDisabled == nil else { return }
        savedIdleTimerDisabled = idleTimerController.isIdleTimerDisabled
        idleTimerController.isIdleTimerDisabled = true
    }

    private func releaseIdleTimerSuppression() {
        guard let previous = savedIdleTimerDisabled else { return }
        savedIdleTimerDisabled = nil
        idleTimerController.isIdleTimerDisabled = previous
    }

    private func beginUploadBackgroundTask() {
        endUploadBackgroundTask()
        uploadBackgroundTaskID = UIApplication.shared.beginBackgroundTask(withName: "VoiceBridgeUpload") { [weak self] in
            MainActor.assumeIsolated {
                // Background URLSession transfers keep running in nsurlsessiond after the
                // ~30-second UIBackgroundTask window expires; only cancel foreground tasks.
                if self?.client.supportsBackgroundUploads != true {
                    self?.uploadTask?.cancel()
                }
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
