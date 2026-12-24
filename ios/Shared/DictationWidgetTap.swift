import Foundation

/// What a tap on the round Lock Screen widget does. Change `current` to switch.
enum DictationWidgetTap {
    /// Runs `ToggleDictationFromWidgetIntent` in the background. Only a real iPhone shows whether iOS lets
    /// a widget button start the microphone.
    case runIntent
    /// Opens the app, which records at once. During a recording the app shows **Stop Dictation**.
    case openApp

    static let current: DictationWidgetTap = .runIntent
    static let appURL = URL(string: "voice-for-terminal://dictate?from=widget")!

    static func isLink(_ url: URL) -> Bool {
        url.query() == appURL.query()
    }
}
