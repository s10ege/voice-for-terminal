import Foundation

/// The computer systems the Receiver installs on, each with its one-line install command.
/// Keep the commands identical to the install sections of the main README.
enum ComputerSystem: String, CaseIterable, Identifiable, Sendable {
    case macOS
    case windows
    case linux

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .macOS: return "macOS"
        case .windows: return "Windows"
        case .linux: return "Linux"
        }
    }

    var installCommand: String {
        switch self {
        case .macOS, .linux:
            return "curl -fsSL https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.sh | bash"
        case .windows:
            return "irm https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.ps1 | iex"
        }
    }

    var installHint: String {
        switch self {
        case .macOS:
            return "Paste this into Terminal on the Mac, as your normal user."
        case .windows:
            return "Paste this into a normal PowerShell window, not one running as administrator."
        case .linux:
            return "Paste this into a terminal as your normal desktop user, not root."
        }
    }
}

/// Shown wherever the app asks for the pairing code. The installer puts voice-qr on every computer system.
enum PairingCodeHint {
    static let showAgain = "To show the code again, type voice-qr on your computer."
}

/// One numbered instruction shown in the setup flow and Setup Guide.
struct SetupStepItem: Equatable, Identifiable, Sendable {
    let number: Int
    let text: String
    let command: String?

    init(number: Int, text: String, command: String? = nil) {
        self.number = number
        self.text = text
        self.command = command
    }

    var id: Int { number }
}

/// How the user plans for their iPhone to reach the Receiver.
/// Changes only what the setup flow and Setup Guide explain; the client always
/// tries Same Wi-Fi first and falls back to Tailscale automatically when both are paired.
enum SetupConnectionMode: String, CaseIterable, Identifiable, Sendable {
    case sameWiFi
    case anywhere

    static let defaultMode: SetupConnectionMode = .sameWiFi

    var id: String { rawValue }

    var title: String {
        switch self {
        case .sameWiFi:
            return "Same Wi-Fi"
        case .anywhere:
            return "Anywhere (needs Tailscale)"
        }
    }

    var subtitle: String {
        switch self {
        case .sameWiFi:
            return "Recommended for desk use. Nothing extra to install on your iPhone or computer."
        case .anywhere:
            return "For cellular, another network, or guest or office Wi-Fi that blocks devices from reaching each other."
        }
    }

    var stepsHeader: String {
        switch self {
        case .sameWiFi:
            return "Pair on the Same Wi-Fi"
        case .anywhere:
            return "Tailscale Walkthrough"
        }
    }

    var stepsSystemImage: String {
        switch self {
        case .sameWiFi:
            return "wifi"
        case .anywhere:
            return "network"
        }
    }

    var stepsFooter: String {
        switch self {
        case .sameWiFi:
            return "Your Receiver is found by name, so a changed IP address needs no new Pairing."
        case .anywhere:
            return "Both paths work side by side: a Pairing QR code with Same Wi-Fi and Tailscale tries Same Wi-Fi first and switches to Tailscale automatically when you are away from that Wi-Fi."
        }
    }

    var accessibilityIdentifier: String {
        switch self {
        case .sameWiFi:
            return "connectionModeSameWiFiButton"
        case .anywhere:
            return "connectionModeAnywhereButton"
        }
    }

    var walkthroughIdentifierPrefix: String {
        switch self {
        case .sameWiFi:
            return "sameWiFi"
        case .anywhere:
            return "tailscale"
        }
    }

    func steps(for system: ComputerSystem) -> [SetupStepItem] {
        switch self {
        case .sameWiFi:
            return [
                SetupStepItem(
                    number: 1,
                    text: "Keep your iPhone on the same Wi-Fi as your computer."
                ),
                SetupStepItem(
                    number: 2,
                    text: "Scan the Pairing QR code your computer shows with Scan Pairing Code."
                ),
                SetupStepItem(
                    number: 3,
                    text: "Tap Save & Test. When iOS asks to find devices on your local network, tap Allow."
                ),
            ]
        case .anywhere:
            let exposeStep: String
            let exposeCommand: String?
            switch system {
            case .macOS, .linux:
                exposeCommand = nil
                exposeStep = "Run the Receiver install command on your computer again. It sets up Tailscale Serve (tailscale serve --bg) and shows a new Pairing QR code with your Tailscale URL."
            case .windows:
                exposeCommand = "tailscale serve --bg http://127.0.0.1:8765"
                exposeStep = "Run this in PowerShell as administrator, then type voice-qr in a new, normal PowerShell window to show the Pairing QR code with your Tailscale URL."
            }

            return [
                SetupStepItem(
                    number: 1,
                    text: "Install Tailscale on your iPhone and on your computer, and sign in to the same Tailscale account on both."
                ),
                SetupStepItem(
                    number: 2,
                    text: "Open login.tailscale.com/admin/dns in a browser, make sure MagicDNS is on, and under HTTPS Certificates choose Enable HTTPS so the Receiver gets an https:// address. If Tailscale prints a link to approve Serve later, open it too."
                ),
                SetupStepItem(
                    number: 3,
                    text: exposeStep,
                    command: exposeCommand
                ),
                SetupStepItem(
                    number: 4,
                    text: "Scan the Pairing QR code with Scan Pairing Code and tap Save & Test, or enter your Tailscale https:// URL and bearer token under Receiver in Settings, tap Save Token and tap Test Connection."
                ),
            ]
        }
    }
}

/// Holds the active step, computer system, and connection choice for the launch setup flow.
struct SetupFlowState: Equatable, Sendable {
    enum Step: Equatable, Sendable {
        case install
        case pair
    }

    var step: Step = .install
    var computerSystem: ComputerSystem = .macOS
    var connectionMode: SetupConnectionMode = .defaultMode

    var navigationTitle: String {
        switch step {
        case .install:
            return "Step 1 of 2"
        case .pair:
            return "Step 2 of 2"
        }
    }

    mutating func advanceToPair() {
        step = .pair
    }

    mutating func returnToInstall() {
        step = .install
    }
}

/// Decides when the two-step setup flow opens on its own: once per launch, and only while
/// no Receiver is paired. Dismissing it (Skip or Done) closes it without changing any Receiver setting.
struct SetupFlowLaunchGate: Equatable {
    private var didEvaluate = false
    private(set) var isPresented = false

    mutating func evaluateAtLaunch(isConfigured: Bool) {
        guard !didEvaluate else { return }
        didEvaluate = true
        isPresented = !isConfigured
    }

    mutating func dismiss() {
        isPresented = false
    }
}

enum ConnectionStatus: Equatable {
    case idle
    case testing
    case connected(ReceiverPath)
    case failed(String)

    var isConnected: Bool {
        if case .connected = self { return true }
        return false
    }

    var isFailed: Bool {
        if case .failed = self { return true }
        return false
    }
}
