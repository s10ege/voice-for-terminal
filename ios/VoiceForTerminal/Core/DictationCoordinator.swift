import AVFoundation
import Foundation
import UIKit

enum VoiceForTerminalError: Error, LocalizedError {
    case liveActivitiesDisabled
    case microphonePermissionRequired
    case notConfigured

    var errorDescription: String? {
        switch self {
        case .liveActivitiesDisabled:
            return "Enable Live Activities for /voice for terminal in iOS Settings."
        case .microphonePermissionRequired:
            return "Open /voice for terminal once to grant microphone permission."
        case .notConfigured:
            return "Open /voice for terminal to set your Receiver URL and token."
        }
    }
}

/// Coordinates lock-screen recording, silence auto-stop, Live Activity updates,
/// and upload (same Wi-Fi first, then Tailscale) with failed-recording retention.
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
                    dictateTimeout: debugConfig.requestTimeout
                ),
                recorder: SampleClipAudioRecorder(clipURL: debugConfig.sampleClipURL)
            )
        }
        #endif
        return DictationCoordinator()
    }

    nonisolated static let unsupportedLinkMessage = "Unsupported link. Use voice-for-terminal://dictate to start dictation."
    nonisolated static let inAppNotConfiguredMessage = "Scan your Receiver's pairing code or enter its URL and bearer token above to dictate."

    @Published private(set) var isRecording: Bool = false
    @Published private(set) var isUploading: Bool = false
    @Published private(set) var pendingRecordingURL: URL?
    @Published private(set) var lastStatusMessage: String?
    @Published private(set) var dictationErrorMessage: String?
    @Published private(set) var pendingPairingRequest: PairingRequest?

    private let settingsStore: SettingsStore
    private let client: DictationClient
    private let recorder: AudioRecording
    private let liveActivityManager: LiveActivityManaging
    private let isMicrophonePermissionGranted: @MainActor () -> Bool
    private let requestMicrophonePermission: @MainActor () async -> Bool
    private let idleTimerController: IdleTimerControlling
    nonisolated(unsafe) private let notificationCenter: NotificationCenter
    private var pendingRecordingLanguage: DictationLanguage = .auto
    private var currentStartedAt: Date?
    private var isStarting = false
    private var savedIdleTimerDisabled: Bool?
    private var uploadTask: Task<String, Error>?
    private var uploadBackgroundTaskID: UIBackgroundTaskIdentifier = .invalid
    nonisolated(unsafe) private var interruptionObserver: NSObjectProtocol?

    init(
        settingsStore: SettingsStore = .shared,
        client: DictationClient = DictationClient(),
        recorder: AudioRecording? = nil,
        liveActivityManager: LiveActivityManaging? = nil,
        isMicrophonePermissionGranted: (@MainActor () -> Bool)? = nil,
        requestMicrophonePermission: (@MainActor () async -> Bool)? = nil,
        observeAudioInterruptions: Bool = true,
        idleTimerController: IdleTimerControlling? = nil,
        notificationCenter: NotificationCenter = .default
    ) {
        self.settingsStore = settingsStore
        self.client = client
        self.recorder = recorder ?? AudioRecorder()
        self.liveActivityManager = liveActivityManager ?? LiveActivityManager()
        self.isMicrophonePermissionGranted = isMicrophonePermissionGranted ?? {
            AVAudioApplication.shared.recordPermission == .granted
        }
        self.requestMicrophonePermission = requestMicrophonePermission ?? Self.defaultRequestMicrophonePermission
        self.idleTimerController = idleTimerController ?? ApplicationIdleTimerController()
        self.notificationCenter = notificationCenter

        if let stored = settingsStore.pendingRecordingURL,
           FileManager.default.fileExists(atPath: stored.path) {
            self.pendingRecordingURL = stored
            self.pendingRecordingLanguage = settingsStore.pendingRecordingLanguage
        } else {
            settingsStore.pendingRecordingURL = nil
            self.pendingRecordingURL = nil
        }

        if observeAudioInterruptions {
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

    func toggleDictationFromApp() async {
        dictationErrorMessage = nil
        if isRecording {
            await stopAndUpload()
            return
        }
        await startDictationFromApp()
    }

    func startDictationFromApp() async {
        guard !isStarting, !isRecording, !isUploading else { return }
        dictationErrorMessage = nil
        do {
            try await startRecording(requestPermissionIfNeeded: true)
        } catch {
            dictationErrorMessage = Self.inAppErrorMessage(for: error)
        }
    }

    @discardableResult
    func handleIncomingURL(_ url: URL) async -> AppURLRoute {
        let route = AppURLRoute.parse(url)
        switch route {
        case .dictate:
            await startDictationFromApp()
        case .unsupported:
            dictationErrorMessage = Self.unsupportedLinkMessage
        }
        return route
    }

    func stagePairingCode(_ scannedCode: String) -> Bool {
        guard let request = PairingRequest.parse(scannedCode) else {
            return false
        }
        pendingPairingRequest = request
        return true
    }

    func cancelPendingPairing() {
        pendingPairingRequest = nil
    }

    func applyPairing(_ request: PairingRequest) throws {
        try settingsStore.saveToken(request.token)
        settingsStore.localReceiver = request.local
        settingsStore.baseURLString = request.tailscaleURL?.absoluteString ?? ""
        dictationErrorMessage = nil
    }

    func startRecording() async throws {
        try await startRecording(requestPermissionIfNeeded: false)
    }

    private func startRecording(requestPermissionIfNeeded: Bool) async throws {
        guard !isStarting, !isRecording, !isUploading else { return }

        guard settingsStore.isConfigured else {
            throw VoiceForTerminalError.notConfigured
        }

        // Gate before touching AVAudioSession: AudioRecordingIntent requires Live Activities.
        guard liveActivityManager.areActivitiesEnabled else {
            throw VoiceForTerminalError.liveActivitiesDisabled
        }

        isStarting = true
        defer { isStarting = false }

        if recorder.requiresMicrophonePermission {
            let granted: Bool
            if requestPermissionIfNeeded {
                granted = await requestMicrophonePermission()
            } else {
                granted = isMicrophonePermissionGranted()
            }
            guard granted else {
                throw VoiceForTerminalError.microphonePermissionRequired
            }
        }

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
            dictationErrorMessage = nil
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
            language: settingsStore.language,
            startedAt: startedAt,
            audioDuration: audioDuration,
            updateLiveActivity: true
        )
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
            language: pendingRecordingLanguage,
            startedAt: Date(),
            audioDuration: nil,
            updateLiveActivity: false
        )
    }

    func discardPendingRecording() {
        guard !isUploading else { return }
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
        language: DictationLanguage,
        startedAt: Date,
        audioDuration: TimeInterval?,
        updateLiveActivity: Bool
    ) async {
        settingsStore.pendingRecordingURL = fileURL
        settingsStore.pendingRecordingLanguage = language

        let endpoints = settingsStore.receiverEndpoints
        guard !endpoints.isEmpty else {
            keepFailedRecording(fileURL, language: language)
            let message = DictationClientError.invalidBaseURL.localizedDescription
            lastStatusMessage = message
            if updateLiveActivity {
                await liveActivityManager.finishFailed(startedAt: startedAt, message: message)
            }
            return
        }

        let token = settingsStore.loadToken()
        isUploading = true

        let request = Task {
            try await client.uploadRecording(
                at: fileURL,
                endpoints: endpoints,
                token: token,
                language: language,
                audioDuration: audioDuration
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
                pendingRecordingLanguage = .auto
            }
            settingsStore.pendingRecordingURL = pendingRecordingURL
            settingsStore.pendingRecordingLanguage = pendingRecordingLanguage
            lastStatusMessage = transcript.isEmpty ? "Sent." : "Sent: \(transcript)"
            // Clear before ending the Live Activity so the UI never shows "Sending" next to the result.
            isUploading = false
            if updateLiveActivity {
                await liveActivityManager.finishSent(startedAt: startedAt, preview: transcript)
            }
        } catch {
            keepFailedRecording(fileURL, language: language)
            let message = error.localizedDescription
            lastStatusMessage = message
            isUploading = false
            if updateLiveActivity {
                await liveActivityManager.finishFailed(startedAt: startedAt, message: message)
            }
        }
    }

    private func keepFailedRecording(_ fileURL: URL, language: DictationLanguage) {
        if let previous = pendingRecordingURL, previous != fileURL {
            try? FileManager.default.removeItem(at: previous)
        }
        settingsStore.pendingRecordingURL = fileURL
        settingsStore.pendingRecordingLanguage = language
        pendingRecordingURL = fileURL
        pendingRecordingLanguage = language
    }

    private func clearPendingRecordingReference() {
        settingsStore.pendingRecordingURL = nil
        pendingRecordingURL = nil
        pendingRecordingLanguage = .auto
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
        uploadBackgroundTaskID = UIApplication.shared.beginBackgroundTask(withName: "VoiceForTerminalUpload") { [weak self] in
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

    private static func inAppErrorMessage(for error: Error) -> String {
        switch error {
        case VoiceForTerminalError.microphonePermissionRequired:
            return OfflineMicTestController.microphonePermissionDeniedMessage
        case VoiceForTerminalError.notConfigured:
            return Self.inAppNotConfiguredMessage
        default:
            return error.localizedDescription
        }
    }

    private static func defaultRequestMicrophonePermission() async -> Bool {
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
