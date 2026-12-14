import AppIntents

/// Registers zero-setup App Shortcuts so VoiceBridge dictation appears in
/// Siri, Spotlight, the Shortcuts app, and the Action Button picker after install.
struct VoiceBridgeShortcuts: AppShortcutsProvider {
    @AppShortcutsBuilder
    static var appShortcuts: [AppShortcut] {
        AppShortcut(
            intent: ToggleDictationIntent(),
            phrases: [
                "Start dictation in \(.applicationName)",
                "Dictate with \(.applicationName)",
                "Dictate in \(.applicationName)",
                "Record with \(.applicationName)",
            ],
            shortTitle: "Start Dictation",
            systemImageName: "mic.fill"
        )
    }
}
