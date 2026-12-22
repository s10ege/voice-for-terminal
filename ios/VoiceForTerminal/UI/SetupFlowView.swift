import SwiftUI

/// Shows the one-line install command for the chosen computer system, with Copy and Share.
struct InstallCommandSection: View {
    @State private var system: ComputerSystem = .macOS
    @State private var didCopy = false

    var body: some View {
        Section {
            Picker("Computer", selection: $system) {
                ForEach(ComputerSystem.allCases) { system in
                    Text(system.displayName).tag(system)
                }
            }
            .pickerStyle(.segmented)
            .accessibilityIdentifier("computerSystemPicker")
            .onChange(of: system) { _, _ in didCopy = false }

            Text(system.installCommand)
                .font(.system(.footnote, design: .monospaced))
                .textSelection(.enabled)
                .accessibilityIdentifier("installCommandText")

            Button {
                UIPasteboard.general.string = system.installCommand
                didCopy = true
            } label: {
                Label(didCopy ? "Copied" : "Copy Command", systemImage: didCopy ? "checkmark" : "doc.on.doc")
            }
            .accessibilityIdentifier("copyInstallCommandButton")

            ShareLink(item: system.installCommand) {
                Label("Share Command", systemImage: "square.and.arrow.up")
            }
            .accessibilityIdentifier("shareInstallCommandButton")
        } header: {
            Label("Install the Receiver on Your Computer", systemImage: "desktopcomputer")
        } footer: {
            Text("\(system.installHint) When it finishes, it shows the Pairing QR code.")
        }
    }
}

/// The two-step flow shown at launch while no Receiver is paired.
struct SetupFlowView: View {
    let pairingStatus: ConnectionStatus
    let pairingError: String?
    let onScan: () -> Void
    let onSkip: () -> Void
    let onFinish: () -> Void

    private enum Step {
        case install
        case pair
    }

    @State private var step: Step = .install

    var body: some View {
        List {
            switch step {
            case .install:
                installStep
            case .pair:
                pairStep
            }
        }
        .navigationTitle(step == .install ? "Step 1 of 2" : "Step 2 of 2")
        .navigationBarTitleDisplayMode(.inline)
        .navigationBarBackButtonHidden()
        .toolbar {
            ToolbarItem(placement: .cancellationAction) {
                Button("Skip", action: onSkip)
                    .accessibilityIdentifier("setupFlowSkipButton")
            }
        }
    }

    @ViewBuilder
    private var installStep: some View {
        Section {
            Text("Install the Receiver on your computer first. It turns your Dictation into text and pastes it where your cursor is.")
                .font(.subheadline)
        }
        .accessibilityIdentifier("setupFlowInstallStep")

        InstallCommandSection()

        Section {
            Button {
                step = .pair
            } label: {
                Text("Next: Pair with Your Receiver")
                    .frame(maxWidth: .infinity)
            }
            .accessibilityIdentifier("setupFlowNextButton")
        } footer: {
            Text("No computer nearby? Tap Skip. You can still use Settings and the Offline Mic Test.")
        }
    }

    @ViewBuilder
    private var pairStep: some View {
        Section {
            Text("Keep your iPhone on the same Wi-Fi as your computer. Point the camera at the Pairing QR code your computer shows, then tap Save & Test. When iOS asks to find devices on your local network, tap Allow.")
                .font(.subheadline)
        }
        .accessibilityIdentifier("setupFlowPairStep")

        Section {
            Button(action: onScan) {
                Label("Scan Pairing Code", systemImage: "qrcode.viewfinder")
            }
            .accessibilityIdentifier("setupFlowScanButton")

            if let pairingError {
                Label(pairingError, systemImage: "exclamationmark.triangle.fill")
                    .font(.footnote)
                    .foregroundStyle(.red)
                    .accessibilityIdentifier("setupFlowPairingError")
            }

            switch pairingStatus {
            case .idle:
                EmptyView()
            case .testing:
                HStack {
                    Text("Testing the connection...")
                    Spacer()
                    ProgressView()
                }
                .accessibilityIdentifier("setupFlowPairingStatus")
            case .connected(let path):
                Label("Connected over \(path.displayName) (/health ok)", systemImage: "checkmark.circle.fill")
                    .font(.footnote)
                    .foregroundStyle(.green)
                    .accessibilityIdentifier("setupFlowPairingStatus")
            case .failed(let message):
                Label(message, systemImage: "exclamationmark.triangle.fill")
                    .font(.footnote)
                    .foregroundStyle(.red)
                    .accessibilityIdentifier("setupFlowPairingStatus")
            }
        } footer: {
            Text("Closed the QR code? Run voice-for-terminal-pair on your computer to show it again.")
        }

        Section {
            if pairingStatus.isConnected {
                Button(action: onFinish) {
                    Text("Done")
                        .frame(maxWidth: .infinity)
                }
                .accessibilityIdentifier("setupFlowDoneButton")
            }

            Button("Back to Install Command") {
                step = .install
            }
            .accessibilityIdentifier("setupFlowBackButton")
        }
    }
}
