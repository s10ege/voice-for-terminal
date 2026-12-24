import AppIntents
import Foundation

/// Action Button, Lock Screen Control, round Lock Screen widget, Control Center, and Shortcuts entry point.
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

/// The Stop button in the Live Activity: stops and sends like the second press of the Trigger, and never starts.
/// `LiveActivityIntent` makes iOS run it in the app's process, where the recording is.
struct StopDictationIntent: LiveActivityIntent {
    static let title: LocalizedStringResource = "Stop Dictation"
    static let openAppWhenRun: Bool = false
    static let isDiscoverable: Bool = false

    init() {}

    func perform() async throws -> some IntentResult {
        #if VOICE_FOR_TERMINAL_APP
        #if DEBUG
        LaunchTrace.log("stop intent begin")
        defer { LaunchTrace.log("stop intent end") }
        #endif
        await stop(DictationCoordinator.shared)
        #endif
        return .result()
    }

    #if VOICE_FOR_TERMINAL_APP
    @MainActor
    func stop(_ coordinator: DictationCoordinator) async {
        await coordinator.stopAndUpload()
    }
    #endif
}
