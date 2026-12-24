import ActivityKit
import AVFoundation
import SwiftUI

struct SettingsView: View {
    @ObservedObject var coordinator: DictationCoordinator
    private let settingsStore: SettingsStore
    let client: DictationClient

    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var micTest = OfflineMicTestController()
    @State private var baseURLText: String = ""
    @State private var localReceiverAddress: String?
    @State private var tokenDraft = TokenDraft()
    @State private var selectedLanguage: DictationLanguage
    @State private var connectionStatus: ConnectionStatus = .idle
    @State private var latestConnectionTest = 0
    @State private var saveError: String?
    @State private var removedWiFiReceiver = false
    @State private var micPermission: AVAudioApplication.recordPermission = AVAudioApplication.shared.recordPermission
    @State private var liveActivitiesEnabled: Bool = ActivityAuthorizationInfo().areActivitiesEnabled
    @State private var navigationPath = NavigationPath()
    @State private var isScanningPairingCode = false
    @State private var scannedPairingCode: String?
    @State private var pairingError: String?
    @State private var setupFlowGate = SetupFlowLaunchGate()

    private enum Destination: Hashable {
        case setupGuide
    }

    private static let cameraDeniedMessage = "Camera access is off. Allow it in iOS Settings -> Apps -> /voice, or enter your Tailscale URL and token in Settings."
    private static let scannerUnavailableMessage = "This iPhone cannot scan pairing codes. Enter your Tailscale URL and token in Settings."

    private var isConfigured: Bool {
        (localReceiverAddress != nil || SettingsStore.normalizeBaseURL(baseURLText) != nil)
            && !tokenDraft.savedToken.isEmpty
    }

    init(
        coordinator: DictationCoordinator,
        settingsStore: SettingsStore = .shared,
        client: DictationClient = .connectionTest
    ) {
        self.coordinator = coordinator
        self.settingsStore = settingsStore
        self.client = client
        _selectedLanguage = State(initialValue: settingsStore.language)
    }

    var body: some View {
        NavigationStack(path: $navigationPath) {
            Form {
                Section {
                    Button {
                        Task { await scanPairingCode() }
                    } label: {
                        Label("Scan Pairing Code", systemImage: "qrcode.viewfinder")
                    }
                    .accessibilityIdentifier("scanPairingCodeButton")

                    if let pairingError {
                        Label(pairingError, systemImage: "exclamationmark.triangle.fill")
                            .font(.footnote)
                            .foregroundStyle(.red)
                            .accessibilityIdentifier("pairingErrorLabel")
                    }

                    if let localReceiverAddress {
                        LabeledContent("Same Wi-Fi", value: localReceiverAddress)
                            .accessibilityIdentifier("localReceiverRow")
                    }

                    TextField("Tailscale URL (optional)", text: $baseURLText)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .onChange(of: baseURLText) { _, newValue in
                            if settingsStore.baseURLString != newValue {
                                connectionStatus = .idle
                            }
                            settingsStore.baseURLString = newValue
                            pairingError = nil
                        }

                    SecureField("Bearer token", text: $tokenDraft.text)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()

                    if tokenDraft.isUnsaved {
                        Text("The change is used only after you tap Save Token.")
                            .font(.footnote)
                        Button("Save Token", action: saveManualToken)
                            .accessibilityIdentifier("saveTokenButton")
                        Button("Undo Change") { tokenDraft.undo() }
                            .accessibilityIdentifier("undoTokenButton")
                    }

                    if removedWiFiReceiver {
                        Text("Same Wi-Fi removed after the token changed - scan the pairing code to restore it.")
                            .font(.footnote)
                    }

                    Button {
                        Task { await testConnection() }
                    } label: {
                        HStack {
                            Text("Test Connection")
                            Spacer()
                            if connectionStatus == .testing {
                                ProgressView()
                            }
                        }
                    }
                    .disabled(connectionStatus == .testing || tokenDraft.isUnsaved)
                    .accessibilityIdentifier("testConnectionButton")

                    if let saveError {
                        Text(saveError)
                            .font(.footnote)
                            .foregroundStyle(.red)
                    }

                    ConnectionStatusLabel(status: connectionStatus, identifier: "connectionStatusLabel")
                } header: {
                    Text("Receiver")
                } footer: {
                    Text("Scan the pairing code your Receiver shows while your iPhone and computer are on the same Wi-Fi. Tailscale is optional: enter your Tailscale HTTPS URL from `tailscale serve` to also dictate away from that Wi-Fi. The token is stored in the iOS Keychain so dictation works while locked.")
                }

                Section {
                    Button {
                        Task { await toggleDictation() }
                    } label: {
                        HStack {
                            if coordinator.isRecording {
                                Label("Stop Dictation", systemImage: "stop.circle.fill")
                                    .foregroundStyle(.red)
                                Spacer()
                                ProgressView()
                                    .tint(.red)
                            } else if coordinator.isUploading {
                                Label("Sending to Receiver...", systemImage: "arrow.up.circle.fill")
                                    .foregroundStyle(.blue)
                                Spacer()
                                ProgressView()
                                    .tint(.blue)
                            } else {
                                Label("Start Dictation", systemImage: "mic.circle.fill")
                            }
                        }
                    }
                    .disabled(
                        coordinator.isUploading
                            || micTest.isRecording
                            || micTest.isPlaying
                            || (!coordinator.isRecording && !isConfigured)
                    )
                    .accessibilityIdentifier("dictateButton")

                    Picker("Language", selection: $selectedLanguage) {
                        ForEach(DictationLanguage.allCases) { language in
                            Text(language.displayName).tag(language)
                        }
                    }
                    .accessibilityIdentifier("languagePicker")
                    .onChange(of: selectedLanguage) { _, newValue in
                        settingsStore.language = newValue
                    }

                    if coordinator.isRecording {
                        Label("Recording - auto-stops after silence", systemImage: "waveform")
                            .font(.footnote)
                            .foregroundStyle(.red)
                            .accessibilityIdentifier("dictationStatusLabel")
                    } else if coordinator.isUploading {
                        Label("Transcribing on Receiver...", systemImage: "sparkles")
                            .font(.footnote)
                            .foregroundStyle(.blue)
                            .accessibilityIdentifier("dictationStatusLabel")
                    }

                    if let dictationError = coordinator.dictationErrorMessage {
                        Label(dictationError, systemImage: "exclamationmark.triangle.fill")
                            .font(.footnote)
                            .foregroundStyle(.red)
                            .accessibilityIdentifier("dictationErrorLabel")
                        if let code = coordinator.microphoneStartErrorCode {
                            Text("Code: \(code)")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .accessibilityIdentifier("microphoneStartErrorCode")
                        }
                    }
                } header: {
                    Text("Dictation")
                } footer: {
                    if isConfigured {
                        Text("Auto leaves language selection to the Receiver (best for mixed Turkish and English). Choose Turkish or English for a faster single-language transcript on every dictation.")
                    } else {
                        Text("Scan your Receiver's pairing code or enter its URL and bearer token above to dictate, or use Offline Mic Test below without a Receiver. Language defaults to Auto (mixed Turkish and English), or can be fixed to Turkish or English.")
                    }
                }

                Section("Device Permissions") {
                    HStack {
                        Label("Microphone", systemImage: "mic.fill")
                        Spacer()
                        if micPermission == .granted {
                            Text("Allowed")
                                .foregroundStyle(.green)
                        } else if let settingsURL = Self.microphoneSettingsURL(for: micPermission) {
                            Link("Open Settings", destination: settingsURL)
                                .accessibilityLabel("Open Settings to allow microphone access")
                        } else {
                            Button("Allow") {
                                Task {
                                    _ = await AVAudioApplication.requestRecordPermission()
                                    micPermission = AVAudioApplication.shared.recordPermission
                                }
                            }
                        }
                    }

                    HStack {
                        Label("Live Activities", systemImage: "rectangle.badge.checkmark")
                        Spacer()
                        Text(liveActivitiesEnabled ? "Enabled" : "Disabled")
                            .foregroundStyle(liveActivitiesEnabled ? .green : .orange)
                    }
                }

                if !coordinator.unsentClips.isEmpty {
                    Section("Unsent Clips") {
                        Text("Clips that could not be sent are kept for up to 1 hour, even if you close the app, then deleted the next time the app runs.")
                            .font(.footnote)
                            .foregroundStyle(.secondary)

                        ForEach(coordinator.unsentClips) { clip in
                            Text("Recorded \(clip.savedAt.formatted(date: .omitted, time: .shortened)), \(clip.language.displayName)")
                                .font(.footnote)

                            if let failure = clip.failure {
                                Text(failure)
                                    .font(.footnote)
                                    .foregroundStyle(.secondary)
                            }

                            Button {
                                Task { await coordinator.retryUnsentClip(clip) }
                            } label: {
                                HStack {
                                    Text("Send Again")
                                    Spacer()
                                    if coordinator.uploadingClipID == clip.id {
                                        ProgressView()
                                    }
                                }
                            }
                            .disabled(!coordinator.canSendAgain || !settingsStore.isConfigured)

                            Button("Discard Clip", role: .destructive) {
                                coordinator.discardUnsentClip(clip)
                            }
                            .disabled(coordinator.uploadingClipID == clip.id)
                        }
                    }
                }

                if let status = coordinator.lastStatusMessage, !status.isEmpty {
                    Section("Last Dictation") {
                        Text(status)
                            .font(.footnote)
                            .accessibilityIdentifier("lastDictationText")
                    }
                }

                Section {
                    Button {
                        Task {
                            await micTest.toggleRecording()
                            refreshPermissionState()
                        }
                    } label: {
                        HStack {
                            if micTest.isRecording {
                                Label("Stop Mic Test", systemImage: "stop.circle.fill")
                                    .foregroundStyle(.red)
                                Spacer()
                                Text(OfflineMicTestController.formattedDuration(micTest.duration))
                                    .font(.subheadline.monospacedDigit())
                                    .foregroundStyle(.secondary)
                                    .accessibilityIdentifier("micTestDurationLabel")
                            } else {
                                Label("Start Mic Test", systemImage: "waveform")
                            }
                        }
                    }
                    .disabled(coordinator.isRecording || coordinator.isUploading)
                    .accessibilityIdentifier("micTestRecordButton")

                    if micTest.isRecording {
                        VStack(alignment: .leading, spacing: 6) {
                            ProgressView(value: micTest.normalizedLevel)
                                .tint(micTest.isSpeechLevel ? .green : .secondary)
                                .accessibilityIdentifier("micTestLevelBar")

                            HStack {
                                Text(micTest.isSpeechLevel ? "Speech detected" : "Recording - auto-stops after silence")
                                    .font(.caption)
                                    .foregroundStyle(micTest.isSpeechLevel ? .green : .secondary)
                                Spacer()
                                Text(String(format: "%.0f dB", clampedMicTestDB))
                                    .font(.caption.monospacedDigit())
                                    .foregroundStyle(.secondary)
                            }
                        }
                        .padding(.vertical, 2)
                    } else if micTest.recordedClipURL != nil {
                        HStack {
                            Text("Recorded Clip")
                            Spacer()
                            Text(OfflineMicTestController.formattedDuration(micTest.duration))
                                .font(.subheadline.monospacedDigit())
                                .foregroundStyle(.secondary)
                                .accessibilityIdentifier("micTestDurationLabel")
                        }

                        Button {
                            micTest.togglePlayback()
                        } label: {
                            if micTest.isPlaying {
                                Label("Stop Playback", systemImage: "stop.fill")
                                    .foregroundStyle(.blue)
                            } else {
                                Label("Play Clip", systemImage: "play.fill")
                            }
                        }
                        .disabled(coordinator.isRecording || coordinator.isUploading)
                        .accessibilityIdentifier("micTestPlayButton")

                        Button("Discard Test Clip", role: .destructive) {
                            micTest.discardClip()
                        }
                        .disabled(micTest.isPlaying)
                        .accessibilityIdentifier("micTestDiscardButton")
                    }

                    if let status = micTest.statusMessage {
                        Text(status)
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                            .accessibilityIdentifier("micTestStatusLabel")
                    }

                    if let error = micTest.errorMessage {
                        Label(error, systemImage: "exclamationmark.triangle.fill")
                            .font(.footnote)
                            .foregroundStyle(.red)
                            .accessibilityIdentifier("micTestErrorLabel")
                    }
                } header: {
                    Text("Offline Mic Test")
                } footer: {
                    Text("Works offline without a Receiver. Records with your microphone using the same silence auto-stop and plays back locally.")
                }

                Section("Setup & Help") {
                    NavigationLink(value: Destination.setupGuide) {
                        Label("Setup Guide", systemImage: "book")
                    }
                    .accessibilityIdentifier("setupGuideLink")

                    Link(destination: AppLinks.privacyPolicyURL) {
                        Label("Privacy Policy", systemImage: "hand.raised")
                    }
                    .accessibilityIdentifier("privacyPolicyLink")

                    Link(destination: AppLinks.supportURL) {
                        Label("Support", systemImage: "questionmark.circle")
                    }
                    .accessibilityIdentifier("supportLink")
                }
            }
            .navigationTitle("/voice for terminal")
            .navigationDestination(for: Destination.self) { destination in
                switch destination {
                case .setupGuide:
                    SetupGuideView()
                }
            }
            .navigationDestination(
                isPresented: Binding(
                    get: { setupFlowGate.isPresented },
                    set: { isPresented in
                        if !isPresented { setupFlowGate.dismiss() }
                    }
                )
            ) {
                SetupFlowView(
                    pairingStatus: connectionStatus,
                    pairingError: pairingError,
                    onScan: { Task { await scanPairingCode() } },
                    onTestAgain: { Task { await testConnection() } },
                    onSkip: { setupFlowGate.dismiss() },
                    onFinish: { setupFlowGate.dismiss() }
                )
            }
            .onAppear {
                #if DEBUG
                LaunchTrace.log("onAppear state=\(UIApplication.shared.applicationState.rawValue) url='\(settingsStore.baseURLString)' configured=\(settingsStore.isConfigured)")
                #endif
                setupFlowGate.evaluateAtLaunch(isConfigured: settingsStore.isConfigured)
                baseURLText = settingsStore.baseURLString
                localReceiverAddress = settingsStore.localReceiver?.displayAddress
                // Coming back from the Setup Guide keeps a token that is typed but not saved.
                if !tokenDraft.isUnsaved {
                    tokenDraft = TokenDraft(savedToken: settingsStore.loadToken())
                }
                selectedLanguage = settingsStore.language
                coordinator.pruneUnsentClips()
                refreshPermissionState()
            }
            .onChange(of: scenePhase) { _, newPhase in
                #if DEBUG
                LaunchTrace.log("scene \(newPhase)")
                #endif
                Self.handleScenePhaseChange(
                    newPhase,
                    isDictationRecording: coordinator.isRecording,
                    micTest: micTest,
                    refreshPermissions: {
                        selectedLanguage = settingsStore.language
                        coordinator.pruneUnsentClips()
                        refreshPermissionState()
                    }
                )
            }
            .onChange(of: coordinator.isRecording) { _, isRecording in
                if isRecording {
                    micTest.stopAll(deactivateAudioSession: false)
                }
            }
        }
        .onOpenURL { url in
            navigationPath = NavigationPath()
            if AppURLRoute.parse(url) == .dictate,
               settingsStore.isConfigured,
               !coordinator.isRecording,
               !coordinator.isUploading
            {
                micTest.stopAll(deactivateAudioSession: false)
            }
            Task {
                await coordinator.handleIncomingURL(url)
                refreshPermissionState()
            }
        }
        .sheet(isPresented: $isScanningPairingCode, onDismiss: handleScannedPairingCode) {
            NavigationStack {
                PairingScannerView { code in
                    scannedPairingCode = code
                    isScanningPairingCode = false
                }
                .ignoresSafeArea(edges: .bottom)
                .overlay(alignment: .bottom) {
                    Text("Point the camera at the pairing code your Receiver shows.")
                        .font(.footnote)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 8)
                        .background(.regularMaterial, in: Capsule())
                        .padding(.bottom, 24)
                }
                .navigationTitle("Scan Pairing Code")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel") {
                            isScanningPairingCode = false
                        }
                    }
                }
            }
        }
        .alert(
            "Pair with Receiver?",
            isPresented: Binding(
                get: { coordinator.pendingPairingRequest != nil },
                set: { isPresented in
                    if !isPresented {
                        coordinator.cancelPendingPairing()
                    }
                }
            ),
            presenting: coordinator.pendingPairingRequest
        ) { request in
            Button("Cancel", role: .cancel) {}
            Button("Save & Test") {
                Task { await confirmPairing(request) }
            }
        } message: { request in
            if isConfigured || settingsStore.isConfigured {
                Text("Save \(request.displayServerAddress) and replace your current Receiver settings? Your bearer token will be stored in the iOS Keychain.")
            } else {
                Text("Save \(request.displayServerAddress) as your Receiver? Your bearer token will be stored in the iOS Keychain.")
            }
        }
    }

    @MainActor
    static func handleScenePhaseChange(
        _ phase: ScenePhase,
        isDictationRecording: Bool,
        micTest: OfflineMicTestController,
        refreshPermissions: () -> Void
    ) {
        switch phase {
        case .active:
            refreshPermissions()
        case .inactive:
            break
        case .background:
            // Never deactivate the shared AVAudioSession while dictation is recording in the background.
            micTest.stopAll(deactivateAudioSession: !isDictationRecording)
        @unknown default:
            break
        }
    }

    static func microphoneSettingsURL(for permission: AVAudioApplication.recordPermission) -> URL? {
        permission == .denied ? URL(string: UIApplication.openSettingsURLString) : nil
    }

    private func refreshPermissionState() {
        micPermission = AVAudioApplication.shared.recordPermission
        liveActivitiesEnabled = ActivityAuthorizationInfo().areActivitiesEnabled
    }

    private var clampedMicTestDB: Float {
        guard micTest.powerDB.isFinite else { return -60 }
        return max(-60, min(0, micTest.powerDB))
    }

    private func toggleDictation() async {
        await coordinator.toggleDictationFromApp()
        refreshPermissionState()
    }

    private func scanPairingCode() async {
        pairingError = nil
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized:
            break
        case .notDetermined:
            guard await AVCaptureDevice.requestAccess(for: .video) else {
                pairingError = Self.cameraDeniedMessage
                return
            }
        default:
            pairingError = Self.cameraDeniedMessage
            return
        }
        guard PairingScannerView.isAvailable else {
            pairingError = Self.scannerUnavailableMessage
            return
        }
        isScanningPairingCode = true
    }

    private func handleScannedPairingCode() {
        guard let code = scannedPairingCode else { return }
        scannedPairingCode = nil
        if !coordinator.stagePairingCode(code) {
            pairingError = PairingRequest.invalidCodeMessage
        }
    }

    private func saveManualToken() {
        pairingError = nil
        do {
            if try tokenDraft.save(to: settingsStore) {
                localReceiverAddress = nil
                removedWiFiReceiver = true
            }
            // The result of a test, also of one that still runs, belongs to the token from before.
            connectionStatus = .idle
            latestConnectionTest += 1
            saveError = nil
        } catch {
            saveError = error.localizedDescription
        }
    }

    private func confirmPairing(_ request: PairingRequest) async {
        do {
            try coordinator.applyPairing(request)
            removedWiFiReceiver = false
            baseURLText = request.tailscaleURL?.absoluteString ?? ""
            localReceiverAddress = request.local?.displayAddress
            tokenDraft = TokenDraft(savedToken: settingsStore.loadToken())
            saveError = nil
            await testConnection()
        } catch {
            connectionStatus = .failed(error.localizedDescription)
        }
    }

    private func testConnection() async {
        let tailscaleText = baseURLText.trimmingCharacters(in: .whitespacesAndNewlines)
        if !tailscaleText.isEmpty && SettingsStore.normalizeBaseURL(tailscaleText) == nil {
            connectionStatus = .failed("Enter a valid https:// URL.")
            return
        }
        settingsStore.baseURLString = baseURLText
        let endpoints = settingsStore.receiverEndpoints
        guard !endpoints.isEmpty else {
            connectionStatus = .failed("Scan the pairing code shown on your laptop, or enter your Tailscale URL.")
            return
        }
        connectionStatus = .testing
        // The same code can be scanned again during a test. Only the newest test shows its result.
        latestConnectionTest += 1
        let test = latestConnectionTest
        do {
            let path = try await client.checkHealth(endpoints: endpoints, token: settingsStore.pairedToken)
            guard test == latestConnectionTest, endpoints == settingsStore.receiverEndpoints else { return }
            connectionStatus = .connected(path)
        } catch {
            guard test == latestConnectionTest, endpoints == settingsStore.receiverEndpoints else { return }
            connectionStatus = .failed(error.localizedDescription)
        }
    }
}
