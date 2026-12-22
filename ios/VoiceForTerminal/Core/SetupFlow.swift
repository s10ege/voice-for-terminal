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

/// Decides when the two-step setup flow opens on its own: once per launch, and only while
/// no Receiver is paired. Skipping closes it without changing any Receiver setting.
struct SetupFlowLaunchGate: Equatable {
    private var didEvaluate = false
    private(set) var isPresented = false

    mutating func evaluateAtLaunch(isConfigured: Bool) {
        guard !didEvaluate else { return }
        didEvaluate = true
        isPresented = !isConfigured
    }

    mutating func skip() {
        isPresented = false
    }

    mutating func finish() {
        isPresented = false
    }
}

/// What step 2 of the setup flow shows after the Pairing code is scanned.
enum SetupPairingStatus: Equatable {
    case notStarted
    case testing
    case connected(String)
    case failed(String)

    var isConnected: Bool {
        if case .connected = self { return true }
        return false
    }
}
