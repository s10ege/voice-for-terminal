import AppIntents
import Foundation

/// Action Button, Lock Screen Control, Control Center, and Shortcuts entry point.
/// Conforms to `AudioRecordingIntent` and `LiveActivityIntent` with
/// `authenticationPolicy = .alwaysAllowed` so iOS can start background microphone
/// recording while the iPhone remains locked without opening the app UI.
struct ToggleDictationIntent: AudioRecordingIntent, LiveActivityIntent {
    static let title: LocalizedStringResource = "Start or Stop Dictation"
    static let description = IntentDescription(
        "Press once to start a dictation to your computer; press again or pause speaking to send."
    )
    static let openAppWhenRun: Bool = false
    static let authenticationPolicy: IntentAuthenticationPolicy = .alwaysAllowed

    #if !VOICE_FOR_TERMINAL_APP
    static let isDiscoverable: Bool = false
    #endif

    init() {}

    func perform() async throws -> some IntentResult {
        #if VOICE_FOR_TERMINAL_APP
        try await DictationCoordinator.shared.toggleDictation()
        #endif
        return .result()
    }
}
