import SwiftUI

struct SetupGuideView: View {
    @State private var computerSystem: ComputerSystem = .macOS
    @State private var connectionMode: SetupConnectionMode = .defaultMode

    var body: some View {
        List {
            Section {
                Text("Your words land where your cursor is, in a terminal, browser, chat, e-mail or document. On GNOME and KDE Plasma, and in a Windows window that runs as administrator, paste them by hand.")
                    .accessibilityIdentifier("dictateAnywhereText")
            }

            InstallCommandSection(system: $computerSystem)

            if computerSystem == .macOS {
                Section {
                    Text("Pasting needs Accessibility. macOS calls the Receiver python3 or python3.12. This is /voice for terminal: a private copy that only it uses. Switch it on once.")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .accessibilityIdentifier("macPermissionNote")
                } header: {
                    Label("Mac permission", systemImage: "lock.shield")
                }
            }

            ConnectionModeSection(selection: $connectionMode)

            ConnectionWalkthroughSection(
                mode: connectionMode,
                system: $computerSystem
            )

            Section {
                GuideStepRow(number: 1, text: "Touch and hold your Lock Screen, tap Customize, then select Lock Screen.", textIdentifier: "guideLockScreenControl")
                GuideStepRow(number: 2, text: "Tap - on a bottom corner control to free a slot, then tap +.")
                GuideStepRow(number: 3, text: "Search for /voice for terminal, choose Dictate, and tap Done.")
            } header: {
                Label("Trigger: Lock Screen Control", systemImage: "lock.fill")
            } footer: {
                Text("Starts without unlocking.")
            }

            Section {
                GuideStepRow(number: 1, text: "Open iOS Settings -> Action Button.", textIdentifier: "guideActionButton")
                GuideStepRow(number: 2, text: "Swipe to Controls and tap Choose a Control.")
                GuideStepRow(number: 3, text: "Search for /voice for terminal and select Dictate.")
            } header: {
                Label("Trigger: Action Button", systemImage: "button.vertical.left.press")
            } footer: {
                Text("Starts without unlocking. Available on iPhones with an Action Button (iPhone 15 Pro and newer).")
            }

            Section {
                GuideStepRow(number: 1, text: "Touch and hold your Lock Screen, tap Customize, then select Lock Screen.", textIdentifier: "guideLockScreenWidget")
                GuideStepRow(number: 2, text: "Tap the row under the clock and choose /voice for terminal.")
                GuideStepRow(number: 3, text: "Add Dictate and tap Done.")
            } header: {
                Label("Trigger: Round Lock Screen Widget", systemImage: "circle.circle")
            } footer: {
                Text("Needs Face ID or your passcode first. If iOS does not allow the start, open the app and start there.")
                    .accessibilityIdentifier("guideWidgetFooter")
            }

            Section {
                GuideStepRow(number: 1, text: "Swipe down from the top-right corner to open Control Center.", textIdentifier: "guideControlCenter")
                GuideStepRow(number: 2, text: "Tap + in the top-left corner, then tap Add a Control.")
                GuideStepRow(number: 3, text: "Search for /voice for terminal and add Dictate.")
            } header: {
                Label("Trigger: Control Center", systemImage: "switch.2")
            } footer: {
                Text("Starts without unlocking.")
            }

            Section {
                Text("Pause for about 10 seconds. To stop sooner, press again or tap Stop in the Live Activity; iOS may ask for Face ID or your passcode first.")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .accessibilityIdentifier("guideStopText")
            } header: {
                Label("Stop and Send", systemImage: "stop.circle")
            }

            Section {
                Text("To start Dictation without unlocking, open iOS Settings -> Face ID & Passcode -> Allow Access When Locked and enable Control Center, Lock Screen Widgets, and Live Activities.")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            } header: {
                Label("Allow While Locked", systemImage: "checkmark.shield")
            }
        }
        .navigationTitle("Setup Guide")
        .navigationBarTitleDisplayMode(.inline)
    }
}
