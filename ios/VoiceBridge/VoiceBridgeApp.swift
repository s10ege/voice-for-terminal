import SwiftUI

@main
struct VoiceBridgeApp: App {
    @StateObject private var coordinator = DictationCoordinator.shared

    var body: some Scene {
        WindowGroup {
            SettingsView(coordinator: coordinator)
        }
    }
}
