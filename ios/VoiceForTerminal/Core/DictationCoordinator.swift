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

    /// A refused start may work a moment later, so `record()` gets one more try. Only a real iPhone shows whether it helps.
    nonisolated static let maxStartAttempts = 2
    nonisolated static let pauseBeforeSecondAttempt: TimeInterval = 0.3
    /// For one tap on the round widget iOS can run its button and open the app. What arrives second
    /// within this time belongs to the same tap.
    nonisolated static let sameWidgetTapTime: TimeInterval = 3
    /// Long enough for an app launch and both tries.
    private static let newAppTime: TimeInterval = 10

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
    private var isStartingFromIntent = false
    /// The app was opened for the tap whose button is just starting. If that fails, the app records.
    private var appRecordsIfIntentFails = false
    private var widgetLinkStartedAt: Date?
    private var widgetStoppedAt: Date?
    private let appState: @MainActor () -> UIApplication.State
    private let createdAt: Date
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
        now: @escaping () -> Date = Date.init,
        appState: (@MainActor () -> UIApplication.State)? = nil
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
        self.appState = appState ?? { UIApplication.shared.applicationState }
        self.createdAt = now()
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

    func toggleDictation(trigger: DictationTrigger = .control) async throws {
        if trigger == .widget, isSameWidgetTap(&widgetLinkStartedAt) { return }
        microphoneStartErrorCode = nil
        if isUploading {
            let error = VoiceForTerminalError.stillSending
            dictationErrorMessage = error.localizedDescription
            await liveActivityManager.updateUploading(startedAt: Date(), message: error.localizedDescription)
            throw error
        }
        if isRecording {
            if trigger == .widget { widgetStoppedAt = now() }
            await stopAndUpload()
        } else {
            try await startRecording(trigger: trigger)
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

    func startDictationFromApp(trigger: DictationTrigger = .app) async {
        microphoneStartErrorCode = nil
        if isUploading {
            dictationErrorMessage = VoiceForTerminalError.stillSending.localizedDescription
            return
        }
        guard !isStarting, !isRecording else { return }
        dictationErrorMessage = nil
        do {
            try await startRecording(trigger: trigger, requestPermissionIfNeeded: true)
        } catch {
            dictationErrorMessage = Self.inAppErrorMessage(for: error)
        }
    }

    @discardableResult
    func handleIncomingURL(_ url: URL) async -> AppURLRoute {
        let route = AppURLRoute.parse(url)
        switch route {
        case .dictate:
            if DictationWidgetTap.isLink(url) {
                await startDictationFromWidgetLink()
            } else {
                await startDictationFromApp(trigger: .link)
            }
        case .unsupported:
            microphoneStartErrorCode = nil
            dictationErrorMessage = Self.unsupportedLinkMessage
        }
        return route
    }

    /// iOS opened the app for a tap on the round widget. The tap can also have run the widget's button.
    private func startDictationFromWidgetLink() async {
        if isSameWidgetTap(&widgetStoppedAt) { return }
        if isStartingFromIntent {
            appRecordsIfIntentFails = true
            return
        }
        await startDictationFromApp(trigger: .widgetLink)
    }

    /// True at most once per mark: a tap has only two ways to arrive.
    private func isSameWidgetTap(_ mark: inout Date?) -> Bool {
        guard let earlier = mark else { return false }
        mark = nil
        return abs(now().timeIntervalSince(earlier)) < Self.sameWidgetTapTime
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

    func startRecording(trigger: DictationTrigger = .control) async throws {
        microphoneStartErrorCode = nil
        do {
            try await startRecording(trigger: trigger, requestPermissionIfNeeded: false)
            // A press during another start returns at once and changes nothing for that start.
            if !isStarting { appRecordsIfIntentFails = false }
        } catch where appRecordsIfIntentFails {
            appRecordsIfIntentFails = false
            await liveActivityManager.endImmediately()
            // In a task of its own, because iOS can have cancelled the intent.
            await Task { await startDictationFromApp(trigger: .widgetLink) }.value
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

    private func startRecording(trigger: DictationTrigger, requestPermissionIfNeeded: Bool) async throws {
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
        isStartingFromIntent = trigger.origin == .intent
        defer {
            isStarting = false
            isStartingFromIntent = false
        }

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
            try await startRecorder(trigger: trigger, startedAt: startedAt)
            currentStartedAt = startedAt
            lastStatusMessage = nil
            dictationErrorMessage = nil
            setRecordingActive(true)
            if trigger == .widgetLink { widgetLinkStartedAt = now() }
        } catch {
            if requestPermissionIfNeeded {
                await liveActivityManager.finishFailed(startedAt: startedAt, message: error.localizedDescription, alert: false)
            }
            throw error
        }
    }

    private func startRecorder(trigger: DictationTrigger, startedAt: Date) async throws {
        var attempt = 1
        var otherAudioWasPlaying = false
        while true {
            do {
                _ = try recorder.startRecording(origin: trigger.origin) { [weak self] reason in
                    Task { @MainActor [weak self] in
                        guard self?.currentStartedAt == startedAt else { return }
                        await self?.handleAutoStop(reason: reason)
                    }
                }
                return
            } catch {
                recorder.cancelRecording()
                // The first try of an in-app start stops other audio, so the second one can miss it.
                if (error as? RecordingStartFailure)?.otherAudioWasPlaying == true { otherAudioWasPlaying = true }
                guard attempt < Self.maxStartAttempts, AudioRecorderError.isRefusedByRecorder(error),
                      await pauseBeforeNextAttempt()
                else {
                    // Keep the original code only in app state, before mapping to safe Lock Screen text.
                    microphoneStartErrorCode = AudioRecorderError.reportCode(for: error, start: RecordingStartReport(
                        trigger: trigger,
                        appState: appState(),
                        appIsNew: now().timeIntervalSince(createdAt) < Self.newAppTime,
                        attempt: attempt,
                        otherAudioWasPlaying: otherAudioWasPlaying
                    ))
                    throw AudioRecorderError.startFailure(error, origin: trigger.origin)
                }
                attempt += 1
            }
        }
    }

    /// False when the start was cancelled meanwhile. The first refusal is reported then.
    private func pauseBeforeNextAttempt() async -> Bool {
        (try? await Task.sleep(nanoseconds: UInt64(Self.pauseBeforeSecondAttempt * 1_000_000_000))) != nil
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

    func dismissSentResult() async {
        await liveActivityManager.dismissSent()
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

        let token = settingsStore.pairedToken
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
            widgetLinkStartedAt = nil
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
