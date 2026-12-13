import ActivityKit
import AVFoundation
import SwiftUI

struct SettingsView: View {
    @ObservedObject var coordinator: DictationCoordinator
    private let settingsStore: SettingsStore
    private let client: DictationClient

    @Environment(\.scenePhase) private var scenePhase
    @State private var baseURLText: String = ""
    @State private var tokenText: String = ""
    @State private var connectionStatus: ConnectionStatus = .idle
    @State private var saveError: String?
    @State private var micPermission: AVAudioApplication.recordPermission = AVAudioApplication.shared.recordPermission
    @State private var liveActivitiesEnabled: Bool = ActivityAuthorizationInfo().areActivitiesEnabled
    #if DEBUG
    @State private var dictationError: String?

    private var isConfigured: Bool {
        SettingsStore.normalizeBaseURL(baseURLText) != nil
            && !tokenText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
    #endif

    private enum ConnectionStatus: Equatable {
        case idle
        case testing
        case connected
        case failed(String)
    }

    init(
        coordinator: DictationCoordinator,
        settingsStore: SettingsStore = .shared,
        client: DictationClient = DictationClient()
    ) {
        self.coordinator = coordinator
        self.settingsStore = settingsStore
        self.client = client
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("https://laptop.tailnet.ts.net", text: $baseURLText)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .onChange(of: baseURLText) { _, newValue in
                            settingsStore.baseURLString = newValue
                        }

                    SecureField("Bearer token", text: $tokenText)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .onChange(of: tokenText) { _, newValue in
                            do {
                                try settingsStore.saveToken(newValue)
                                saveError = nil
                            } catch {
                                saveError = error.localizedDescription
                            }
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
                    .disabled(connectionStatus == .testing)
                    .accessibilityIdentifier("testConnectionButton")

                    if let saveError {
                        Text(saveError)
                            .font(.footnote)
                            .foregroundStyle(.red)
                    }

                    connectionStatusView
                } header: {
                    Text("Laptop Receiver")
                } footer: {
                    Text("Use your Tailscale HTTPS URL from `tailscale serve`. The token is stored in the iOS Keychain so dictation works while locked.")
                }

                #if DEBUG
                Section("Dictation") {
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
                                Label("Sending to Laptop...", systemImage: "arrow.up.circle.fill")
                                    .foregroundStyle(.blue)
                                Spacer()
                                ProgressView()
                                    .tint(.blue)
                            } else {
                                Label("Start Dictation", systemImage: "mic.circle.fill")
                            }
                        }
                    }
                    .disabled(coordinator.isUploading || (!coordinator.isRecording && !isConfigured))
                    .accessibilityIdentifier("dictateButton")

                    if coordinator.isRecording {
                        Label("Listening - auto-stops after silence", systemImage: "waveform")
                            .font(.footnote)
                            .foregroundStyle(.red)
                            .accessibilityIdentifier("dictationStatusLabel")
                    } else if coordinator.isUploading {
                        Label("Transcribing on laptop...", systemImage: "sparkles")
                            .font(.footnote)
                            .foregroundStyle(.blue)
                            .accessibilityIdentifier("dictationStatusLabel")
                    }

                    if let dictationError {
                        Label(dictationError, systemImage: "exclamationmark.triangle.fill")
                            .font(.footnote)
                            .foregroundStyle(.red)
                            .accessibilityIdentifier("dictationErrorLabel")
                    }
                }
                #endif

                Section("Device Permissions") {
                    HStack {
                        Label("Microphone", systemImage: "mic.fill")
                        Spacer()
                        if micPermission == .granted {
                            Text("Allowed")
                                .foregroundStyle(.green)
                        } else {
                            Button(micPermission == .undetermined ? "Allow" : "Denied") {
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

                if coordinator.pendingRecordingURL != nil {
                    Section("Unsent Recording") {
                        Text("The last recording was saved after an upload failure.")
                            .font(.footnote)
                            .foregroundStyle(.secondary)

                        Button {
                            Task { await coordinator.retryPendingRecording() }
                        } label: {
                            HStack {
                                Text("Retry Upload")
                                Spacer()
                                if coordinator.isUploading {
                                    ProgressView()
                                }
                            }
                        }
                        .disabled(coordinator.isUploading || !settingsStore.isConfigured)

                        Button("Discard Recording", role: .destructive) {
                            coordinator.discardPendingRecording()
                        }
                        .disabled(coordinator.isUploading)
                    }
                }

                if let status = coordinator.lastStatusMessage, !status.isEmpty {
                    Section("Last Dictation") {
                        Text(status)
                            .font(.footnote)
                            .accessibilityIdentifier("lastDictationText")
                    }
                }
            }
            .navigationTitle("VoiceBridge")
            .onAppear {
                baseURLText = settingsStore.baseURLString
                tokenText = settingsStore.loadToken()
                refreshPermissionState()
            }
            .onChange(of: scenePhase) { _, newPhase in
                if newPhase == .active {
                    refreshPermissionState()
                }
            }
        }
    }

    @ViewBuilder
    private var connectionStatusView: some View {
        switch connectionStatus {
        case .idle, .testing:
            EmptyView()
        case .connected:
            Label("Connected (/health ok)", systemImage: "checkmark.circle.fill")
                .font(.footnote)
                .foregroundStyle(.green)
                .accessibilityIdentifier("connectionStatusLabel")
        case .failed(let message):
            Label(message, systemImage: "exclamationmark.triangle.fill")
                .font(.footnote)
                .foregroundStyle(.red)
                .accessibilityIdentifier("connectionStatusLabel")
        }
    }

    private func refreshPermissionState() {
        micPermission = AVAudioApplication.shared.recordPermission
        liveActivitiesEnabled = ActivityAuthorizationInfo().areActivitiesEnabled
    }

    #if DEBUG
    private func toggleDictation() async {
        dictationError = nil
        do {
            try await coordinator.toggleDictation()
        } catch {
            dictationError = error.localizedDescription
        }
    }
    #endif

    private func testConnection() async {
        guard let url = SettingsStore.normalizeBaseURL(baseURLText) else {
            connectionStatus = .failed("Enter a valid https:// URL.")
            return
        }
        settingsStore.baseURLString = baseURLText
        connectionStatus = .testing
        do {
            try await client.checkHealth(baseURL: url)
            connectionStatus = .connected
        } catch {
            connectionStatus = .failed(error.localizedDescription)
        }
    }
}
