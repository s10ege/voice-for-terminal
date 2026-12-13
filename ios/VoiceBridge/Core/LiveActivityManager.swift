import ActivityKit
import Foundation

enum LiveActivityError: Error, LocalizedError {
    case activitiesDisabled

    var errorDescription: String? {
        switch self {
        case .activitiesDisabled:
            return "Live Activities are disabled for VoiceBridge. Enable them in iOS Settings."
        }
    }
}

/// Manages the mandatory Live Activity required by `AudioRecordingIntent`.
@MainActor
final class LiveActivityManager {
    private var currentActivity: Activity<DictationActivityAttributes>?

    var areActivitiesEnabled: Bool {
        ActivityAuthorizationInfo().areActivitiesEnabled
    }

    var hasActiveActivity: Bool {
        currentActivity != nil
    }

    func startListening(startedAt: Date) async throws {
        guard areActivitiesEnabled else {
            throw LiveActivityError.activitiesDisabled
        }

        for stale in Activity<DictationActivityAttributes>.activities {
            await stale.end(nil, dismissalPolicy: .immediate)
        }
        currentActivity = nil

        let attributes = DictationActivityAttributes(sessionID: UUID().uuidString)
        let content = ActivityContent(
            state: .listening(startedAt: startedAt),
            staleDate: nil
        )
        currentActivity = try Activity<DictationActivityAttributes>.request(
            attributes: attributes,
            content: content,
            pushType: nil
        )
    }

    func updateUploading(startedAt: Date) async {
        guard let activity = currentActivity else { return }
        let content = ActivityContent(
            state: .uploading(startedAt: startedAt),
            staleDate: nil
        )
        await activity.update(content)
    }

    func finishSent(startedAt: Date, preview: String) async {
        guard let activity = currentActivity else { return }
        let content = ActivityContent(
            state: .sent(startedAt: startedAt, preview: preview),
            staleDate: nil
        )
        await activity.end(
            content,
            dismissalPolicy: .after(Date().addingTimeInterval(4))
        )
        currentActivity = nil
    }

    func finishFailed(startedAt: Date, message: String) async {
        guard let activity = currentActivity else { return }
        let content = ActivityContent(
            state: .failed(startedAt: startedAt, message: message),
            staleDate: nil
        )
        await activity.end(
            content,
            dismissalPolicy: .after(Date().addingTimeInterval(8))
        )
        currentActivity = nil
    }

    func endImmediately() async {
        guard let activity = currentActivity else { return }
        await activity.end(nil, dismissalPolicy: .immediate)
        currentActivity = nil
    }
}
