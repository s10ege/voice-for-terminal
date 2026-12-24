import AVFoundation
import Foundation
import Security
import UIKit

enum VoiceForTerminalError: Error, LocalizedError, CustomLocalizedStringResourceConvertible {
    case liveActivitiesDisabled
    case microphonePermissionRequired
    case notConfigured
    case stillSending
    case unlockRequired
    case cannotStartActivity
    case cannotReadPairing

    var errorDescription: String? { String(localized: localizedStringResource) }

    var localizedStringResource: LocalizedStringResource {
        switch self {
        case .unlockRequired:
            return "Unlock your iPhone once, then try again."
        case .cannotReadPairing:
            return "Could not read your Pairing. Open the app and try again."
        case .cannotStartActivity:
            return "Could not start a Live Activity. Open the app and try again."
        case .stillSending:
            return "Still sending the last Clip. Press again when it is done."
        case .liveActivitiesDisabled:
            return "Enable Live Activities for /voice in iOS Settings."
        case .microphonePermissionRequired:
            return "Open the app and allow microphone access."
        case .notConfigured:
            return "Open the app to pair with your Receiver."
        }
    }
}

/// Background execution time owned by one upload, so ending it never ends a newer upload's time.
@MainActor
private final class UploadBackgroundTask {
    private var id: UIBackgroundTaskIdentifier = .invalid

    init(onExpiration: @escaping @MainActor @Sendable () -> Void) {
        id = UIApplication.shared.beginBackgroundTask(withName: "VoiceForTerminalUpload") {
            // The owner calls end() after it reports the cancelled upload. Ending here could suspend
            // the app before the Lock Screen says that the Clip was not sent.
            MainActor.assumeIsolated { onExpiration() }
        }
    }

    func end() {
        guard id != .invalid else { return }
        UIApplication.shared.endBackgroundTask(id)
        id = .invalid
    }
}

/// Coordinates lock-screen recording, silence auto-stop, Live Activity updates,
/// and upload (same Wi-Fi first, then Tailscale) with Unsent Clip retention.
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
                recorder: SampleClipAudioRecorder(
                    clipURL: debugConfig.sampleClipURL,
                    autoStopDelay: debugConfig.autoStopDelay
                )
            )
        }
        #endif
        return DictationCoordinator()
    }

    nonisolated static let unsupportedLinkMessage = "Unsupported link. Use voice-for-terminal://dictate to start dictation."
    nonisolated static let inAppNotConfiguredMessage = "Scan your Receiver's pairing code or enter its URL and bearer token above to dictate."

    @Published private(set) var isRecording: Bool = false
    @Published private(set) var isUploading: Bool = false
    @Published private(set) var unsentClips: [UnsentClip] = []
    @Published private(set) var uploadingClipID: String?
    @Published private(set) var lastStatusMessage: String?
    @Published private(set) var dictationErrorMessage: String?
    @Published private(set) var microphoneStartErrorCode: String?
    @Published private(set) var pendingPairingRequest: PairingRequest?

    private let settingsStore: SettingsStore
    private let client: DictationClient
    private let recorder: AudioRecording
    private let liveActivityManager: LiveActivityManaging
    private let isMicrophonePermissionGranted: @MainActor () -> Bool
    private let requestMicrophonePermission: @MainActor () async -> Bool
    private let idleTimerController: IdleTimerControlling
    nonisolated(unsafe) private let notificationCenter: NotificationCenter
    private let now: () -> Date
    private var currentStartedAt: Date?
    private var isStarting = false
    private var savedIdleTimerDisabled: Bool?
    private var uploadTask: Task<String, Error>?
    nonisolated(unsafe) private var interruptionObserver: NSObjectProtocol?
    nonisolated(unsafe) private var resetObserver: NSObjectProtocol?

    init(
        settingsStore: SettingsStore = .shared,
        client: DictationClient = DictationClient(),
        recorder: AudioRecording? = nil,
        liveActivityManager: LiveActivityManaging? = nil,
        isMicrophonePermissionGranted: (@MainActor () -> Bool)? = nil,
        requestMicrophonePermission: (@MainActor () async -> Bool)? = nil,
        observeAudioInterruptions: Bool = true,
        idleTimerController: IdleTimerControlling? = nil,
        notificationCenter: NotificationCenter = .default,
        now: @escaping () -> Date = Date.init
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
        self.now = now
        pruneUnsentClips()
        if UIApplication.shared.isProtectedDataAvailable {
            settingsStore.removeUnlistedRecordings()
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
                MainActor.assumeIsolated { self?.scheduleInterruptedStop() }
            }
            resetObserver = notificationCenter.addObserver(
                forName: AVAudioSession.mediaServicesWereResetNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated { self?.scheduleInterruptedStop() }
            }
        }
    }

    deinit {
        if let interruptionObserver {
            notificationCenter.removeObserver(interruptionObserver)
        }
        if let resetObserver {
            notificationCenter.removeObserver(resetObserver)
        }
    }

    private func scheduleInterruptedStop() {
        guard let startedAt = currentStartedAt else { return }
        Task { @MainActor [weak self] in
            guard self?.currentStartedAt == startedAt else { return }
            await self?.stopAndUpload(reason: .interrupted)
        }
    }

    func toggleDictation() async throws {
        microphoneStartErrorCode = nil
        if isUploading {
            let error = VoiceForTerminalError.stillSending
            dictationErrorMessage = error.localizedDescription
            await liveActivityManager.updateUploading(startedAt: Date(), message: error.localizedDescription)
            throw error
        }
        if isRecording {
            await stopAndUpload()
        } else {
            try await startRecording()
        }
    }

    func toggleDictationFromApp() async {
        microphoneStartErrorCode = nil
        dictationErrorMessage = nil
        if isRecording {
            await stopAndUpload()
            return
        }
        await startDictationFromApp()
    }

    func startDictationFromApp() async {
        microphoneStartErrorCode = nil
        if isUploading {
            dictationErrorMessage = VoiceForTerminalError.stillSending.localizedDescription
            return
        }
        guard !isStarting, !isRecording else { return }
        dictationErrorMessage = nil
        do {
            try await startRecording(origin: .app, requestPermissionIfNeeded: true)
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
            microphoneStartErrorCode = nil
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
        microphoneStartErrorCode = nil
    }

    func startRecording() async throws {
        microphoneStartErrorCode = nil
        do {
            try await startRecording(origin: .intent, requestPermissionIfNeeded: false)
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            dictationErrorMessage = Self.inAppErrorMessage(for: error)
            if liveActivityManager.areActivitiesEnabled {
                await liveActivityManager.finishFailed(startedAt: Date(), message: error.localizedDescription, alert: false)
            }
            throw error
        }
    }

    private func startRecording(origin: RecordingOrigin, requestPermissionIfNeeded: Bool) async throws {
        pruneUnsentClips()
        guard !isStarting, !isRecording, !isUploading else { return }

        do {
            guard try settingsStore.checkConfiguration() else {
                throw VoiceForTerminalError.notConfigured
            }
        } catch KeychainError.unhandledStatus(errSecInteractionNotAllowed) {
            throw VoiceForTerminalError.unlockRequired
        } catch is KeychainError {
            throw VoiceForTerminalError.cannotReadPairing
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
        do {
            try await liveActivityManager.startListening(startedAt: startedAt)
        } catch let error as VoiceForTerminalError {
            throw error
        } catch {
            throw VoiceForTerminalError.cannotStartActivity
        }

        if Task.isCancelled {
            await liveActivityManager.endImmediately()
            throw CancellationError()
        }

        do {
            _ = try recorder.startRecording(origin: origin) { [weak self] reason in
                Task { @MainActor [weak self] in
                    guard self?.currentStartedAt == startedAt else { return }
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
            // Keep the original code only in app state, before mapping to safe Lock Screen text.
            microphoneStartErrorCode = AudioRecorderError.reportCode(for: error)
            let failure = AudioRecorderError.startFailure(error, origin: origin)
            if requestPermissionIfNeeded {
                await liveActivityManager.finishFailed(startedAt: startedAt, message: failure.localizedDescription, alert: false)
            }
            throw failure
        }
    }

    func stopAndUpload(reason: SilenceDetector.StopReason? = nil) async {
        guard isRecording else { return }
        setRecordingActive(false)

        let startedAt = currentStartedAt ?? Date()
        currentStartedAt = nil

        // Keep the background process alive across audio session deactivation and HTTP upload.
        let backgroundTask = beginUploadBackgroundTask()
        defer { backgroundTask.end() }

        guard let fileURL = recorder.stopRecording() else {
            if let cutOff = Self.cutOffDescription(for: reason) {
                let message = "\(cutOff). No Clip to send."
                lastStatusMessage = message
                await liveActivityManager.finishFailed(startedAt: startedAt, message: message, alert: false)
            } else {
                await liveActivityManager.endImmediately()
            }
            return
        }

        let audioDuration = max(0, Date().timeIntervalSince(startedAt))
        await uploadFile(
            fileURL,
            language: settingsStore.language,
            startedAt: startedAt,
            audioDuration: audioDuration,
            updateLiveActivity: true,
            reason: reason
        )
    }

    /// False while a Dictation is recorded or a Clip is being sent.
    var canSendAgain: Bool {
        !isRecording && !isUploading
    }

    func retryUnsentClip(_ clip: UnsentClip) async {
        pruneUnsentClips()
        guard !isStarting, canSendAgain,
              settingsStore.unsentClips.contains(where: { $0.id == clip.id })
        else { return }
        let backgroundTask = beginUploadBackgroundTask()
        defer { backgroundTask.end() }
        await uploadFile(
            settingsStore.fileURL(for: clip),
            language: clip.language,
            startedAt: Date(),
            audioDuration: nil,
            updateLiveActivity: false
        )
        await dismissFailedSendsIfNoClipIsLeft()
    }

    func discardUnsentClip(_ clip: UnsentClip) {
        guard uploadingClipID != clip.id else { return }
        try? FileManager.default.removeItem(at: settingsStore.fileURL(for: clip))
        removeUnsentClip(clip)
        lastStatusMessage = nil
        Task { await dismissFailedSendsIfNoClipIsLeft() }
    }

    /// "Open the app to send again" is wrong once every Unsent Clip was sent or discarded.
    private func dismissFailedSendsIfNoClipIsLeft() async {
        guard unsentClips.isEmpty else { return }
        await liveActivityManager.dismissFailedSends()
    }

    /// Deletes every Unsent Clip that is an hour old (file and list entry) and drops entries whose file is gone.
    /// A clip being sent right now is left alone.
    func pruneUnsentClips() {
        let current = now()
        for clip in settingsStore.unsentClips where clip.id != uploadingClipID {
            let fileURL = settingsStore.fileURL(for: clip)
            if clip.isExpired(at: current) {
                try? FileManager.default.removeItem(at: fileURL)
                removeUnsentClip(clip)
            } else if !FileManager.default.fileExists(atPath: fileURL.path) {
                removeUnsentClip(clip)
            }
        }
        publishUnsentClips()
    }

    private func handleAutoStop(reason: SilenceDetector.StopReason) async {
        guard isRecording else { return }

        if reason == .noSpeechTimeout {
            setRecordingActive(false)
            let startedAt = currentStartedAt ?? Date()
            currentStartedAt = nil
            let backgroundTask = beginUploadBackgroundTask()
            defer { backgroundTask.end() }
            recorder.cancelRecording()
            let message = "No speech detected."
            lastStatusMessage = message
            await liveActivityManager.finishFailed(startedAt: startedAt, message: message, alert: false)
            return
        }

        await stopAndUpload(reason: reason)
    }

    private static func cutOffDescription(for reason: SilenceDetector.StopReason?) -> String? {
        switch reason {
        case .interrupted:
            return "Interrupted"
        case .maxDurationReached:
            return "Stopped after \(Int(SilenceDetector.defaultMaxDuration / 60)) minutes"
        default:
            return nil
        }
    }

    private func uploadFile(
        _ fileURL: URL,
        language: DictationLanguage,
        startedAt: Date,
        audioDuration: TimeInterval?,
        updateLiveActivity: Bool,
        reason: SilenceDetector.StopReason? = nil
    ) async {
        let cutOff = Self.cutOffDescription(for: reason)
        // The clip is on the Unsent Clip list before the request starts, so a relaunch mid-upload
        // still finds it, and nothing a later upload does can replace it.
        saveUnsentClip(fileURL, language: language)

        let endpoints = settingsStore.receiverEndpoints
        guard !endpoints.isEmpty else {
            lastStatusMessage = DictationClientError.invalidBaseURL.localizedDescription
            saveFailure(DictationClientError.invalidBaseURL, fileName: fileURL.lastPathComponent)
            pruneUnsentClips()
            if updateLiveActivity {
                await reportSendFailure(DictationClientError.invalidBaseURL, fileURL: fileURL, startedAt: startedAt)
            }
            return
        }

        let token = settingsStore.loadToken()
        isUploading = true
        uploadingClipID = fileURL.lastPathComponent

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

        if updateLiveActivity {
            await liveActivityManager.updateUploading(startedAt: startedAt, message: nil)
        }

        do {
            let transcript = try await request.value
            removeUnsentClip(fileName: fileURL.lastPathComponent)
            let state: DictationActivityAttributes.ContentState
            if let cutOff {
                let result = "\(cutOff), sent what was recorded."
                lastStatusMessage = "\(result) \(transcript)"
                let detail = reason == .interrupted ? "Sent what was recorded." : result
                state = .init(phase: .interrupted, startedAt: startedAt, detail: detail)
            } else {
                lastStatusMessage = "Sent: \(transcript)"
                state = .sent(startedAt: startedAt, preview: transcript)
            }
            finishUpload()
            await liveActivityManager.finishSent(state)
        } catch {
            lastStatusMessage = (cutOff.map { "\($0). " } ?? "") + error.localizedDescription
            saveFailure(error, fileName: fileURL.lastPathComponent)
            finishUpload()
            await reportSendFailure(error, fileURL: fileURL, startedAt: startedAt)
        }
    }

    private func reportSendFailure(_ error: Error, fileURL: URL, startedAt: Date) async {
        let kept = unsentClips.contains { $0.fileName == fileURL.lastPathComponent }
        await liveActivityManager.finishFailed(
            startedAt: startedAt,
            message: DictationClientError.liveActivityMessage(for: error, kept: kept),
            alert: true
        )
    }

    /// Runs before the Live Activity ends: the UI never shows "Sending" next to the result, and a
    /// new upload may start while that end is still pending.
    private func finishUpload() {
        isUploading = false
        if dictationErrorMessage == VoiceForTerminalError.stillSending.localizedDescription {
            dictationErrorMessage = nil
        }
        uploadingClipID = nil
        uploadTask = nil
        pruneUnsentClips()
    }

    /// A new recording is listed only once its first upload fails; a clip being retried stays listed.
    private func publishUnsentClips() {
        unsentClips = settingsStore.unsentClips.filter { clip in
            clip.id != uploadingClipID || unsentClips.contains { $0.id == clip.id }
        }
    }

    private func saveUnsentClip(_ fileURL: URL, language: DictationLanguage) {
        var clips = settingsStore.unsentClips
        // A retry keeps the original save time, so a clip never outlives its hour.
        if let index = clips.firstIndex(where: { $0.fileName == fileURL.lastPathComponent }) {
            // The reason of the last try says nothing about this one, which iOS can cut off.
            clips[index].failure = nil
            settingsStore.unsentClips = clips
            publishUnsentClips()
        } else {
            clips.append(UnsentClip(fileName: fileURL.lastPathComponent, language: language, savedAt: now()))
            settingsStore.unsentClips = clips
        }
    }

    /// Last Dictation is gone after iOS closed the app, the reason next to the clip is not.
    private func saveFailure(_ error: Error, fileName: String) {
        var clips = settingsStore.unsentClips
        guard let index = clips.firstIndex(where: { $0.fileName == fileName }) else { return }
        clips[index].failure = DictationClientError.storedReason(for: error)
        settingsStore.unsentClips = clips
    }

    private func removeUnsentClip(_ clip: UnsentClip) {
        removeUnsentClip(fileName: clip.fileName)
    }

    private func removeUnsentClip(fileName: String) {
        settingsStore.unsentClips.removeAll { $0.fileName == fileName }
        publishUnsentClips()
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

    private func beginUploadBackgroundTask() -> UploadBackgroundTask {
        UploadBackgroundTask { [weak self] in
            self?.uploadTask?.cancel()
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
