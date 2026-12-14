import SwiftUI
import UIKit

@MainActor
final class VoiceBridgeAppDelegate: NSObject, UIApplicationDelegate {
    func application(
        _ application: UIApplication,
        handleEventsForBackgroundURLSession identifier: String,
        completionHandler: @escaping () -> Void
    ) {
        DictationCoordinator.shared.handleBackgroundURLSessionEvents(
            identifier: identifier,
            completionHandler: completionHandler
        )
    }
}

@main
struct VoiceBridgeApp: App {
    @UIApplicationDelegateAdaptor(VoiceBridgeAppDelegate.self) private var appDelegate
    @StateObject private var coordinator = DictationCoordinator.shared

    var body: some Scene {
        WindowGroup {
            SettingsView(coordinator: coordinator)
        }
    }
}
