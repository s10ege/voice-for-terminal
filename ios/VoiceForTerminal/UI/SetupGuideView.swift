import SwiftUI

struct SetupGuideView: View {
    var body: some View {
        List {
            Section {
                GuideStepRow(number: 1, text: "Connect your iPhone to the same Wi-Fi as your computer.")
                GuideStepRow(number: 2, text: "On your computer, run voice-for-terminal-pair to show the pairing QR code.")
                GuideStepRow(number: 3, text: "In /voice for terminal, tap Scan Pairing Code and point the camera at the code.")
                GuideStepRow(number: 4, text: "Tap Save & Test. When iOS asks to find devices on your local network, tap Allow.")
            } header: {
                Label("Pair with Your Receiver", systemImage: "qrcode.viewfinder")
            } footer: {
                Text("The same Wi-Fi is all you need. Your Receiver is found by name, so a changed IP address needs no new pairing.")
            }

            Section {
                Text("Tailscale is optional. Use it to dictate away from your Wi-Fi, or on a network that blocks devices from reaching each other. Set up Tailscale on your computer and iPhone, re-run the installer on your computer, and scan the new pairing code. You can also enter your Receiver's Tailscale https:// URL and bearer token manually under Receiver.")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            } header: {
                Label("Away from Your Wi-Fi (Optional)", systemImage: "network")
            }

            Section {
                GuideStepRow(number: 1, text: "Touch and hold your Lock Screen, tap Customize, then select Lock Screen.")
                GuideStepRow(number: 2, text: "Tap - on a bottom corner control to free a slot, then tap +.")
                GuideStepRow(number: 3, text: "Search for /voice for terminal, choose Dictate, and tap Done.")
            } header: {
                Label("Lock Screen Control", systemImage: "lock.fill")
            }

            Section {
                GuideStepRow(number: 1, text: "Swipe down from the top-right corner to open Control Center.")
                GuideStepRow(number: 2, text: "Tap + in the top-left corner, then tap Add a Control.")
                GuideStepRow(number: 3, text: "Search for /voice for terminal and add Dictate.")
            } header: {
                Label("Control Center", systemImage: "switch.2")
            }

            Section {
                GuideStepRow(number: 1, text: "Open iOS Settings -> Action Button.")
                GuideStepRow(number: 2, text: "Swipe to Controls and tap Choose a Control.")
                GuideStepRow(number: 3, text: "Search for /voice for terminal and select Dictate.")
            } header: {
                Label("Action Button", systemImage: "button.vertical.left.press")
            } footer: {
                Text("Available on iPhones with an Action Button (iPhone 15 Pro and newer).")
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
