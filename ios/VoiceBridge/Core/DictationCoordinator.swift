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
                    dictateTimeout: debugConfig.requestTimeout ?? DictationClient.defaultDictateTimeout
                ),
                recorder: SampleClipAudioRecorder(clipURL: debugConfig.sampleClipURL)
            )
        }
        #endif
        return DictationCoordinator()
    }

    nonisolated static let unsupportedLinkMessage = "Unsupported link. Use voicebridge://dictate or a pairing QR code."
    nonisolated static let inAppNotConfiguredMessage = "Enter your laptop URL and bearer token above to dictate."

    @Published private(set) var isRecording: Bool = false
    @Published private(set) var isUploading: Bool = false
    @Published private(set) var pendingRecordingURL: URL?
    @Published private(set) var lastStatusMessage: String?
    @Published private(set) var dictationErrorMessage: String?
    @Published private(set) var pendingPairingRequest: PairingRequest?

    var requiresMicrophonePermission: Bool {
        recorder.requiresMicrophonePermission
    }

    private let settingsStore: SettingsStore
    private let client: DictationClient
    private let recorder: AudioRecording
    private let liveActivityManager: LiveActivityManaging
    private let isMicrophonePermissionGranted: @MainActor () -> Bool
    private let requestMicrophonePermission: @MainActor () async -> Bool
    private var currentStartedAt: Date?
    private var isStarting = false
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
        observeAudioInterruptions: Bool = true
    ) {
        self.settingsStore = settingsStore
        self.client = client
        self.recorder = recorder ?? AudioRecorder()
        self.liveActivityManager = liveActivityManager ?? LiveActivityManager()
        self.isMicrophonePermissionGranted = isMicrophonePermissionGranted ?? {
            AVAudioApplication.shared.recordPermission == .granted
        }
        self.requestMicrophonePermission = requestMicrophonePermission ?? Self.defaultRequestMicrophonePermission

        if let stored = settingsStore.pendingRecordingURL,
           FileManager.default.fileExists(atPath: stored.path) {
            self.pendingRecordingURL = stored
        } else {
            settingsStore.pendingRecordingURL = nil
            self.pendingRecordingURL = nil
        }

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
                    await self?.stopAndUpload()
                }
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
        case .pair(let request):
            dictationErrorMessage = nil
            pendingPairingRequest = request
        case .invalidPair(let message):
            dictationErrorMessage = message
        case .unsupported:
            dictationErrorMessage = Self.unsupportedLinkMessage
        }
        return route
    }

    func cancelPendingPairing() {
        pendingPairingRequest = nil
    }

    @discardableResult
    func confirmPendingPairing() throws -> URL? {
        guard let request = pendingPairingRequest else { return nil }
        return try applyPairing(request)
    }

    @discardableResult
    func applyPairing(_ request: PairingRequest) throws -> URL {
        guard let normalized = SettingsStore.normalizeBaseURL(request.baseURL.absoluteString) else {
            throw DictationClientError.invalidBaseURL
        }
        let trimmedToken = request.token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedToken.isEmpty else {
            throw DictationClientError.missingToken
        }
        try settingsStore.saveToken(trimmedToken)
        settingsStore.baseURLString = normalized.absoluteString
        if pendingPairingRequest == request {
            pendingPairingRequest = nil
        }
        dictationErrorMessage = nil
        return normalized
    }

    func startRecording() async throws {
        try await startRecording(requestPermissionIfNeeded: false)
    }

    private func startRecording(requestPermissionIfNeeded: Bool) async throws {
        guard !isStarting, !isRecording, !isUploading else { return }

        guard settingsStore.isConfigured else {
            throw VoiceBridgeError.notConfigured
        }

        // Gate before touching AVAudioSession: AudioRecordingIntent requires Live Activities.
        guard liveActivityManager.areActivitiesEnabled else {
            throw VoiceBridgeError.liveActivitiesDisabled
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
                throw VoiceBridgeError.microphonePermissionRequired
            }
        }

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
            dictationErrorMessage = nil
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

    private static func inAppErrorMessage(for error: Error) -> String {
        switch error {
        case VoiceBridgeError.microphonePermissionRequired:
            return OfflineMicTestController.microphonePermissionDeniedMessage
        case VoiceBridgeError.notConfigured:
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
