import ActivityKit
import Foundation

@MainActor
protocol LiveActivityManaging: AnyObject {
    var areActivitiesEnabled: Bool { get }
    func startListening(startedAt: Date) async throws
    func updateUploading(startedAt: Date, message: String?) async
    func finishSent(_ state: DictationActivityAttributes.ContentState) async
    func finishFailed(startedAt: Date, message: String, alert: Bool) async
    func dismissFailedSends() async
    func endImmediately() async
}

/// Manages the mandatory Live Activity required by `AudioRecordingIntent`.
@MainActor
final class LiveActivityManager: LiveActivityManaging {
    private var currentActivity: Activity<DictationActivityAttributes>?
    private var interruptedActivity: Activity<DictationActivityAttributes>?
    /// Ended, but still on the Lock Screen with the hint to send again.
    private var failedSends: [Activity<DictationActivityAttributes>] = []

    init() {
        // A Lock Screen press may start a new activity before this task runs.
        let leftovers = Activity<DictationActivityAttributes>.activities
        Task {
            for activity in leftovers {
                await activity.end(nil, dismissalPolicy: .immediate)
            }
        }
    }

    static func content(
        for state: DictationActivityAttributes.ContentState,
        now: Date = Date()
    ) -> ActivityContent<DictationActivityAttributes.ContentState> {
        let staleDate: Date?
        switch state.phase {
        case .listening:
            staleDate = now.addingTimeInterval(SilenceDetector.defaultMaxDuration + 15)
        case .uploading:
            // Allow both connection checks and time to finish the request.
            staleDate = now.addingTimeInterval(DictationClient.maxDictateTimeout + 30)
        default:
            staleDate = nil
        }
        return ActivityContent(state: state, staleDate: staleDate)
    }

    /// A call can last a while and an alert can be missed, so those results stay longer.
    static func visibleTime(for phase: DictationActivityAttributes.Phase, alert: Bool = false) -> TimeInterval {
        if alert || phase == .interrupted { return 15 * 60 }
        return phase == .sent ? 4 : 15
    }

    var areActivitiesEnabled: Bool {
        ActivityAuthorizationInfo().areActivitiesEnabled
    }

    func startListening(startedAt: Date) async throws {
        try start(.listening(startedAt: startedAt))
        let interrupted = interruptedActivity
        interruptedActivity = nil
        await interrupted?.end(nil, dismissalPolicy: .immediate)
    }

    private func start(_ state: DictationActivityAttributes.ContentState) throws {
        currentActivity = try Activity.request(
            attributes: DictationActivityAttributes(sessionID: UUID().uuidString),
            content: Self.content(for: state),
            pushType: nil
        )
    }

    func updateUploading(startedAt: Date, message: String?) async {
        var state = DictationActivityAttributes.ContentState.uploading(startedAt: startedAt)
        if let message {
            state.detail = message
            // Send Again normally has no activity. A press during it needs one until the result.
            if currentActivity == nil, areActivitiesEnabled {
                try? start(state)
                return
            }
        }
        await currentActivity?.update(Self.content(for: state))
    }

    func finishSent(_ state: DictationActivityAttributes.ContentState) async {
        guard let activity = currentActivity else { return }
        let content = Self.content(for: state)
        // Drop the reference first: a new dictation may start while this end is pending.
        currentActivity = nil
        if state.phase == .interrupted { interruptedActivity = activity }
        await activity.end(
            content,
            dismissalPolicy: .after(Date().addingTimeInterval(Self.visibleTime(for: state.phase)))
        )
    }

    func finishFailed(startedAt: Date, message: String, alert: Bool) async {
        let state = DictationActivityAttributes.ContentState.failed(startedAt: startedAt, message: message)
        // A rejected start has no Listening activity. Never create one for a routine in-app retry.
        if currentActivity == nil, !alert, areActivitiesEnabled {
            try? start(state)
        }
        guard let activity = currentActivity else { return }
        let content = Self.content(for: state)
        // Drop the reference first: a new dictation may start while this end is pending.
        currentActivity = nil
        if alert {
            failedSends.append(activity)
            await activity.update(content, alertConfiguration: AlertConfiguration(
                title: "Dictation failed", body: "\(message)", sound: .default
            ))
        }
        await activity.end(
            content,
            dismissalPolicy: .after(Date().addingTimeInterval(Self.visibleTime(for: state.phase, alert: alert)))
        )
    }

    func dismissFailedSends() async {
        let activities = failedSends
        failedSends = []
        for activity in activities {
            await activity.end(nil, dismissalPolicy: .immediate)
        }
    }

    func endImmediately() async {
        guard let activity = currentActivity else { return }
        currentActivity = nil
        await activity.end(nil, dismissalPolicy: .immediate)
    }
}
