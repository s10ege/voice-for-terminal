import SwiftUI

@main
struct VoiceForTerminalApp: App {
    @StateObject private var coordinator = DictationCoordinator.shared

    init() {
        #if DEBUG
        LaunchTrace.logStart()
        LaunchTrace.log("before reset url='\(SettingsStore.shared.baseURLString)' configured=\(SettingsStore.shared.isConfigured)")
        DebugLaunchConfiguration.resetPairingIfRequested()
        LaunchTrace.log("after reset url='\(SettingsStore.shared.baseURLString)' configured=\(SettingsStore.shared.isConfigured)")
        #endif
    }

    var body: some Scene {
        WindowGroup {
            SettingsView(coordinator: coordinator)
        }
    }
}
