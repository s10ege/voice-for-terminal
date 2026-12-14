import ActivityKit
import Foundation

@MainActor
protocol LiveActivityManaging: AnyObject {
    var areActivitiesEnabled: Bool { get }
    func startListening(startedAt: Date) async throws
    func updateUploading(startedAt: Date) async
    func finishSent(startedAt: Date, preview: String) async
    func finishFailed(startedAt: Date, message: String) async
    func endImmediately() async
}

/// Manages the mandatory Live Activity required by `AudioRecordingIntent`.
@MainActor
final class LiveActivityManager: LiveActivityManaging {
    private var currentActivity: Activity<DictationActivityAttributes>?

    var areActivitiesEnabled: Bool {
        ActivityAuthorizationInfo().areActivitiesEnabled
    }

    func startListening(startedAt: Date) async throws {
        for stale in Activity<DictationActivityAttributes>.activities {
            await stale.end(nil, dismissalPolicy: .immediate)
        }
        currentActivity = nil

        let attributes = DictationActivityAttributes(sessionID: UUID().uuidString)
        let content = ActivityContent<DictationActivityAttributes.ContentState>(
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
        guard let activity = activeActivity() else { return }
        let content = ActivityContent<DictationActivityAttributes.ContentState>(
            state: .uploading(startedAt: startedAt),
            staleDate: nil
        )
        await activity.update(content)
    }

    func finishSent(startedAt: Date, preview: String) async {
        guard let activity = activeActivity() else { return }
        let content = ActivityContent<DictationActivityAttributes.ContentState>(
            state: .sent(startedAt: startedAt, preview: preview),
            staleDate: nil
        )
        // Drop the reference first: a new dictation may start while this end is pending.
        currentActivity = nil
        await activity.end(
            content,
            dismissalPolicy: .after(Date().addingTimeInterval(4))
        )
    }

    func finishFailed(startedAt: Date, message: String) async {
        guard let activity = activeActivity() else { return }
        let content = ActivityContent<DictationActivityAttributes.ContentState>(
            state: .failed(startedAt: startedAt, message: message),
            staleDate: nil
        )
        // Drop the reference first: a new dictation may start while this end is pending.
        currentActivity = nil
        await activity.end(
            content,
            dismissalPolicy: .after(Date().addingTimeInterval(8))
        )
    }

    func endImmediately() async {
        guard let activity = activeActivity() else { return }
        currentActivity = nil
        await activity.end(nil, dismissalPolicy: .immediate)
    }

    private func activeActivity() -> Activity<DictationActivityAttributes>? {
        currentActivity ?? Activity<DictationActivityAttributes>.activities.first
    }
}
