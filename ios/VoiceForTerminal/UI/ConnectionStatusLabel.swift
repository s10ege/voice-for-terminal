import SwiftUI

/// Shows the result of a Receiver health check. Shows nothing before or during the check.
struct ConnectionStatusLabel: View {
    let status: ConnectionStatus
    let identifier: String

    var body: some View {
        switch status {
        case .idle, .testing:
            EmptyView()
        case .connected(let path):
            Label("Connected over \(path.displayName) (/health ok)", systemImage: "checkmark.circle.fill")
                .font(.footnote)
                .foregroundStyle(.green)
                .accessibilityIdentifier(identifier)
        case .failed(let message):
            Label(message, systemImage: "exclamationmark.triangle.fill")
                .font(.footnote)
                .foregroundStyle(.red)
                .accessibilityIdentifier(identifier)
        }
    }
}
