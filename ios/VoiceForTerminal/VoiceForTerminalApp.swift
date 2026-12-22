import SwiftUI

@main
struct VoiceForTerminalApp: App {
    @StateObject private var coordinator = DictationCoordinator.shared

    init() {
        #if DEBUG
        DebugLaunchConfiguration.resetPairingIfRequested()
        #endif
    }

    var body: some Scene {
        WindowGroup {
            SettingsView(coordinator: coordinator)
        }
    }
}
