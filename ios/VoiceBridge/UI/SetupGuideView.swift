import SwiftUI

struct SetupGuideView: View {
    var body: some View {
        List {
            Section {
                GuideStepRow(number: 1, text: "Touch and hold your Lock Screen, tap Customize, then select Lock Screen.")
                GuideStepRow(number: 2, text: "Tap - on a bottom corner control to free a slot, then tap +.")
                GuideStepRow(number: 3, text: "Search for VoiceBridge, choose Dictate, and tap Done.")
            } header: {
                Label("Lock Screen Control", systemImage: "lock.fill")
            }

            Section {
                GuideStepRow(number: 1, text: "Swipe down from the top-right corner to open Control Center.")
                GuideStepRow(number: 2, text: "Tap + in the top-left corner, then tap Add a Control.")
                GuideStepRow(number: 3, text: "Search for VoiceBridge and add Dictate.")
            } header: {
                Label("Control Center", systemImage: "switch.2")
            }

            Section {
                GuideStepRow(number: 1, text: "Open iOS Settings -> Action Button.")
                GuideStepRow(number: 2, text: "Swipe to Controls and tap Choose a Control.")
                GuideStepRow(number: 3, text: "Search for VoiceBridge and select Dictate.")
            } header: {
                Label("Action Button", systemImage: "button.vertical.left.press")
            } footer: {
                Text("Available on iPhones with an Action Button (iPhone 15 Pro and newer).")
            }

            Section {
                GuideStepRow(number: 1, text: "Open the Apple Shortcuts app, tap +, search for VoiceBridge, and add Start or Stop Dictation.")
                GuideStepRow(number: 2, text: "Open iOS Settings -> Accessibility -> Touch -> Back Tap.")
                GuideStepRow(number: 3, text: "Choose Double Tap or Triple Tap and select your VoiceBridge shortcut.")
            } header: {
                Label("Back Tap", systemImage: "hand.tap")
            } footer: {
                Text("An option to try on iPhones without an Action Button. This path has not been verified on a device yet; if it does not start dictation, use the Lock Screen or Control Center control instead.")
            }

            Section {
                Text("To start dictation without unlocking, open iOS Settings -> Face ID & Passcode -> Allow Access When Locked and enable Control Center, Lock Screen Widgets, and Live Activities.")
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

private struct GuideStepRow: View {
    let number: Int
    let text: String

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Text("\(number).")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(.secondary)
                .frame(width: 20, alignment: .trailing)
            Text(text)
                .font(.subheadline)
        }
        .padding(.vertical, 2)
    }
}
