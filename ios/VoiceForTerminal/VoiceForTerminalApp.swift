import SwiftUI

@main
struct VoiceForTerminalApp: App {
    @StateObject private var coordinator = DictationCoordinator.shared

    var body: some Scene {
        WindowGroup {
            SettingsView(coordinator: coordinator)
        }
    }
}
