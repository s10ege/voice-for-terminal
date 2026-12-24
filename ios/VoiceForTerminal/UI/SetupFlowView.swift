import SwiftUI

/// Chooses the computer system the install command and Tailscale steps are for.
struct ComputerSystemPicker: View {
    @Binding var system: ComputerSystem
    let identifier: String

    var body: some View {
        Picker("Computer", selection: $system) {
            ForEach(ComputerSystem.allCases) { system in
                Text(system.displayName).tag(system)
            }
        }
        .pickerStyle(.segmented)
        .accessibilityIdentifier(identifier)
    }
}

/// Shows the one-line install command for the chosen computer system, with Copy and Share.
struct InstallCommandSection: View {
    @Binding var system: ComputerSystem

    var body: some View {
        Section {
            ComputerSystemPicker(system: $system, identifier: "computerSystemPicker")

            SetupCommandRows(command: system.installCommand, identifierPrefix: "install")
                .id(system)
        } header: {
            Label("Install the Receiver on Your Computer", systemImage: "desktopcomputer")
        } footer: {
            Text("\(system.installHint) When it finishes, it shows the Pairing QR code. Run it again anytime to show the code again.")
        }
    }
}

/// Command text and actions shared by install and Tailscale instructions.
struct SetupCommandRows: View {
    let command: String
    let identifierPrefix: String
    @State private var didCopy = false

    var body: some View {
        Group {
            Text(command)
                .font(.system(.footnote, design: .monospaced))
                .textSelection(.enabled)
                .accessibilityIdentifier("\(identifierPrefix)CommandText")

            Button {
                UIPasteboard.general.string = command
                didCopy = true
            } label: {
                Label(didCopy ? "Copied" : "Copy Command", systemImage: didCopy ? "checkmark" : "doc.on.doc")
            }
            .accessibilityIdentifier("copy\(identifierPrefix.capitalized)CommandButton")

            ShareLink(item: command) {
                Label("Share Command", systemImage: "square.and.arrow.up")
            }
            .accessibilityIdentifier("share\(identifierPrefix.capitalized)CommandButton")
        }
        .onChange(of: command) { _, _ in didCopy = false }
    }
}

/// Lets the user choose between Same Wi-Fi (default) and Anywhere (needs Tailscale).
struct ConnectionModeSection: View {
    @Binding var selection: SetupConnectionMode

    var body: some View {
        Section {
            ForEach(SetupConnectionMode.allCases) { mode in
                Button {
                    selection = mode
                } label: {
                    HStack(alignment: .top, spacing: 12) {
                        Image(systemName: selection == mode ? "checkmark.circle.fill" : "circle")
                            .foregroundStyle(selection == mode ? Color.accentColor : Color.secondary)
                            .font(.title3)
                            .accessibilityHidden(true)

                        VStack(alignment: .leading, spacing: 3) {
                            Text(mode.title)
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(.primary)
                            Text(mode.subtitle)
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                        }
                        Spacer(minLength: 0)
                    }
                    .contentShape(Rectangle())
                    .padding(.vertical, 2)
                }
                .buttonStyle(.plain)
                .accessibilityIdentifier(mode.accessibilityIdentifier)
                .accessibilityAddTraits(selection == mode ? .isSelected : [])
            }
        } header: {
            Label("How Your iPhone Reaches Your Computer", systemImage: "network")
        }
    }
}

/// Displays the numbered Pairing or Tailscale steps for the selected connection mode and computer system.
/// Only the Tailscale steps depend on the computer system, so only they show its picker.
struct ConnectionWalkthroughSection: View {
    let mode: SetupConnectionMode
    @Binding var system: ComputerSystem

    var body: some View {
        Section {
            if mode == .anywhere {
                ComputerSystemPicker(system: $system, identifier: "tailscaleComputerSystemPicker")
            }

            ForEach(mode.steps(for: system)) { item in
                GuideStepRow(
                    number: item.number,
                    text: item.text,
                    textIdentifier: "\(mode.walkthroughIdentifierPrefix)Step\(item.number)"
                )
                if let command = item.command {
                    SetupCommandRows(command: command, identifierPrefix: "tailscale")
                }
            }
        } header: {
            Label(mode.stepsHeader, systemImage: mode.stepsSystemImage)
        } footer: {
            Text(mode.stepsFooter)
                .accessibilityIdentifier("\(mode.walkthroughIdentifierPrefix)Footer")
        }
    }
}

struct GuideStepRow: View {
    let number: Int
    let text: String
    var textIdentifier: String? = nil

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Text("\(number).")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(.secondary)
                .frame(width: 20, alignment: .trailing)
            stepText
        }
        .padding(.vertical, 2)
    }

    @ViewBuilder
    private var stepText: some View {
        if let textIdentifier {
            Text(text)
                .font(.subheadline)
                .textSelection(.enabled)
                .accessibilityIdentifier(textIdentifier)
        } else {
            Text(text)
                .font(.subheadline)
                .textSelection(.enabled)
        }
    }
}

/// The two-step flow shown at launch while no Receiver is paired.
struct SetupFlowView: View {
    let pairingStatus: ConnectionStatus
    let pairingError: String?
    let onScan: () -> Void
    let onTestAgain: () -> Void
    let onSkip: () -> Void
    let onFinish: () -> Void

    @State private var flowState = SetupFlowState()

    var body: some View {
        List {
            switch flowState.step {
            case .install:
                installStep
            case .pair:
                pairStep
            }
        }
        .id(flowState.step)
        .navigationTitle(flowState.navigationTitle)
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

        InstallCommandSection(system: $flowState.computerSystem)

        Section {
            Button {
                flowState.advanceToPair()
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
        ConnectionModeSection(selection: $flowState.connectionMode)

        ConnectionWalkthroughSection(
            mode: flowState.connectionMode,
            system: $flowState.computerSystem
        )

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

            if pairingStatus == .testing {
                HStack {
                    Text("Testing the connection...")
                    Spacer()
                    ProgressView()
                }
                .accessibilityIdentifier("setupFlowPairingStatus")
            }

            ConnectionStatusLabel(status: pairingStatus, identifier: "setupFlowPairingStatus")

            if pairingStatus.isFailed {
                Button("Test Again", action: onTestAgain)
                    .accessibilityIdentifier("setupFlowTestAgainButton")
            }
        } footer: {
            Text("Closed the QR code? Run the install command on your computer again to show it.")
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
                flowState.returnToInstall()
            }
            .accessibilityIdentifier("setupFlowBackButton")
        }
    }
}
