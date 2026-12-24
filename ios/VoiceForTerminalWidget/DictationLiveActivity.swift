import ActivityKit
import AppIntents
import SwiftUI
import WidgetKit

struct DictationLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: DictationActivityAttributes.self) { context in
            LockScreenBannerView(state: context.state.displayed(isStale: context.isStale))
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                .activityBackgroundTint(Color.black.opacity(0.85))
                .activitySystemActionForegroundColor(.white)
        } dynamicIsland: { context in
            let state = context.state.displayed(isStale: context.isStale)
            return DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Label(title(for: state.phase), systemImage: iconName(for: state.phase))
                        .font(.headline)
                        .foregroundStyle(tint(for: state.phase))
                        .lineLimit(1)
                        .minimumScaleFactor(0.7)
                        .dynamicTypeSize(...DynamicTypeSize.xxxLarge)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    if state.phase == .listening {
                        Text(state.startedAt, style: .timer)
                            .font(.headline.monospacedDigit())
                            .foregroundStyle(.white)
                            .multilineTextAlignment(.trailing)
                            .lineLimit(1)
                            .minimumScaleFactor(0.7)
                            // A timer takes all the width it is offered and leaves the title too little.
                            .frame(width: 56, alignment: .trailing)
                            // Keeps the last digit clear of the island's rounded edge.
                            .padding(.trailing, 4)
                            .dynamicTypeSize(...DynamicTypeSize.xxxLarge)
                    }
                }
                DynamicIslandExpandedRegion(.bottom) {
                    HStack(spacing: 12) {
                        Text(subtitle(for: state))
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                            .lineLimit(3)
                            .minimumScaleFactor(0.8)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .privacySensitive(state.isDetailPrivacySensitive)
                        if state.showsStopButton {
                            StopButton()
                        }
                    }
                    .dynamicTypeSize(...(state.showsStopButton ? DynamicTypeSize.xxxLarge : .accessibility5))
                }
            } compactLeading: {
                Image(systemName: iconName(for: state.phase))
                    .accessibilityLabel(title(for: state.phase))
                    .foregroundStyle(tint(for: state.phase))
            } compactTrailing: {
                if state.phase == .listening {
                    Text(state.startedAt, style: .timer)
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.white)
                        .frame(width: 44, alignment: .trailing)
                } else {
                    Text(shortStatus(for: state.phase))
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(tint(for: state.phase))
                }
            } minimal: {
                Image(systemName: iconName(for: state.phase))
                    .accessibilityLabel(title(for: state.phase))
                    .foregroundStyle(tint(for: state.phase))
            }
        }
    }

    private func title(for phase: DictationActivityAttributes.Phase) -> String {
        switch phase {
        case .listening: "Recording"
        case .uploading: "Sending"
        case .sent: "Sent"
        case .interrupted: "Interrupted"
        case .failed: "Failed"
        }
    }

    private func shortStatus(for phase: DictationActivityAttributes.Phase) -> String {
        switch phase {
        case .listening: "REC"
        case .uploading: "..."
        case .sent: "Sent"
        case .interrupted: "Ended"
        case .failed: "Err"
        }
    }

    private func iconName(for phase: DictationActivityAttributes.Phase) -> String {
        switch phase {
        case .listening: "mic.fill"
        case .uploading: "arrow.up.circle.fill"
        case .sent: "checkmark.circle.fill"
        case .failed, .interrupted: "exclamationmark.triangle.fill"
        }
    }

    private func tint(for phase: DictationActivityAttributes.Phase) -> Color {
        switch phase {
        case .listening: .red
        case .uploading: .blue
        case .sent: .green
        case .failed, .interrupted: .orange
        }
    }

    private func subtitle(for state: DictationActivityAttributes.ContentState) -> String {
        if let detail = state.detail, !detail.isEmpty {
            return detail
        }
        switch state.phase {
        case .listening:
            return "Speak now - auto-stops after silence"
        case .uploading:
            return "Sending to Receiver..."
        case .sent:
            return "Transcript sent"
        case .interrupted:
            return "Open the app to check the last Dictation."
        case .failed:
            return "Sending failed"
        }
    }
}

private struct StopButton: View {
    var body: some View {
        Button(intent: StopDictationIntent()) {
            Text("Stop")
                .font(.headline)
                .foregroundStyle(.white)
                .fixedSize()
                .padding(.horizontal, 14)
                .frame(minWidth: 64, minHeight: 44)
                .background(.red, in: Capsule())
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Stop and send")
    }
}

private struct LockScreenBannerView: View {
    let state: DictationActivityAttributes.ContentState

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: iconName)
                .font(.title2)
                .foregroundStyle(tintColor)
                .frame(width: 32)
                .accessibilityHidden(true)

            VStack(alignment: .leading, spacing: 2) {
                HStack {
                    Text(titleText)
                        .font(.headline)
                        .foregroundStyle(.white)
                        .lineLimit(1)
                        .minimumScaleFactor(0.7)
                        .layoutPriority(1)
                    Spacer()
                    if state.phase == .listening {
                        Text(state.startedAt, style: .timer)
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(.white.opacity(0.9))
                            .multilineTextAlignment(.trailing)
                            .lineLimit(1)
                            .minimumScaleFactor(0.7)
                            .frame(maxWidth: 64, alignment: .trailing)
                    }
                }
                if let detail = detailText {
                    Text(detail)
                        .font(.subheadline)
                        .foregroundStyle(.white.opacity(0.8))
                        .lineLimit(3)
                        .minimumScaleFactor(0.8)
                        .privacySensitive(state.isDetailPrivacySensitive)
                }
            }

            if state.showsStopButton {
                StopButton()
            }
        }
        // Larger text would push the timer or the button out of the 160 points iOS allows.
        .dynamicTypeSize(...(state.showsStopButton ? DynamicTypeSize.xxxLarge : .accessibility5))
    }

    private var titleText: String {
        switch state.phase {
        case .listening: "Recording"
        case .uploading: "Sending"
        case .sent: "Sent"
        case .interrupted: "Interrupted"
        case .failed: "Dictation Failed"
        }
    }

    private var detailText: String? {
        if let detail = state.detail, !detail.isEmpty {
            return detail
        }
        return state.phase == .listening ? "Auto-stops after ~10s of silence" : nil
    }

    private var iconName: String {
        switch state.phase {
        case .listening: "mic.fill"
        case .uploading: "arrow.up.circle.fill"
        case .sent: "checkmark.circle.fill"
        case .failed, .interrupted: "exclamationmark.triangle.fill"
        }
    }

    private var tintColor: Color {
        switch state.phase {
        case .listening: .red
        case .uploading: .blue
        case .sent: .green
        case .failed, .interrupted: .orange
        }
    }
}
