import AppIntents
import Foundation

/// Action Button, Lock Screen Control, Control Center, and Shortcuts entry point.
/// Conforms to `AudioRecordingIntent` and `LiveActivityIntent` with
/// `authenticationPolicy = .alwaysAllowed` so iOS can start background microphone
/// recording while the iPhone remains locked without opening the app UI.
struct ToggleDictationIntent: AudioRecordingIntent, LiveActivityIntent {
    static let title: LocalizedStringResource = "Start or Stop Dictation"
    static let description = IntentDescription(
        "Press once to start recording to your laptop; press again or pause speaking to send."
    )
    static let openAppWhenRun: Bool = false
    static let authenticationPolicy: IntentAuthenticationPolicy = .alwaysAllowed

    #if !VOICEBRIDGE_APP
    static let isDiscoverable: Bool = false
    #endif

    init() {}

    func perform() async throws -> some IntentResult {
        #if VOICEBRIDGE_APP
        try await DictationCoordinator.shared.toggleDictation()
        #endif
        return .result()
    }
}

#if VOICEBRIDGE_APP
struct VoiceBridgeShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(
            intent: ToggleDictationIntent(),
            phrases: [
                "Dictate with \(.applicationName)",
                "Start \(.applicationName) dictation",
            ],
            shortTitle: "Dictate",
            systemImageName: "mic.fill"
        )
    }
}
#endif
