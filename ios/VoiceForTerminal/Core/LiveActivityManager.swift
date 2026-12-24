import ActivityKit
import Foundation
import UIKit

@MainActor
protocol LiveActivityManaging: AnyObject {
    var areActivitiesEnabled: Bool { get }
    func startListening(startedAt: Date) async throws
    func updateUploading(startedAt: Date, message: String?) async
    func finishSent(_ state: DictationActivityAttributes.ContentState) async
    func finishFailed(startedAt: Date, message: String, alert: Bool) async
    func dismissSent() async
    func dismissFailedSends() async
    func endImmediately() async
}

/// Manages the mandatory Live Activity required by `AudioRecordingIntent`.
@MainActor
final class LiveActivityManager: LiveActivityManaging {
    private var currentActivity: Activity<DictationActivityAttributes>?
    private var interruptedActivity: Activity<DictationActivityAttributes>?
    private var sentActivity: Activity<DictationActivityAttributes>?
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
        // While an earlier result is still shown, the running Dictation has the main place in the Dynamic Island.
        return ActivityContent(state: state, staleDate: staleDate, relevanceScore: staleDate == nil ? 0 : 1)
    }

    /// A call can last a while and an alert can be missed, so those results stay longer.
    static func visibleTime(for phase: DictationActivityAttributes.Phase, alert: Bool = false) -> TimeInterval {
        if alert || phase == .interrupted { return 15 * 60 }
        return phase == .sent ? 4 : 15
    }

    /// iOS removes an ended activity from the Dynamic Island at once, so a result stays a few seconds before
    /// the end. In front, the app shows the result itself. The last 5 seconds in the background are for the end.
    static func resultPause(isInBackground: Bool, backgroundTime: TimeInterval) -> TimeInterval {
        isInBackground ? max(0, min(4, backgroundTime - 5)) : 0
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
        if state.phase == .sent { sentActivity = activity }
        await finish(activity, with: content, visibleTime: Self.visibleTime(for: state.phase))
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
        if alert { failedSends.append(activity) }
        await finish(
            activity,
            with: content,
            visibleTime: Self.visibleTime(for: state.phase, alert: alert),
            alertMessage: alert ? message : nil
        )
    }

    /// Shows the result, then ends the activity. The pause does not add to the time on the Lock Screen.
    private func finish(
        _ activity: Activity<DictationActivityAttributes>,
        with content: ActivityContent<DictationActivityAttributes.ContentState>,
        visibleTime: TimeInterval,
        alertMessage: String? = nil
    ) async {
        let dismissalDate = Date().addingTimeInterval(visibleTime)
        await Self.showResult {
            if let alertMessage {
                await activity.update(content, alertConfiguration: AlertConfiguration(
                    title: "Dictation failed", body: "\(alertMessage)", sound: .default
                ))
            } else {
                await activity.update(content)
            }
        } pause: {
            Self.resultPause(
                isInBackground: UIApplication.shared.applicationState == .background,
                backgroundTime: UIApplication.shared.backgroundTimeRemaining
            )
        } end: {
            await activity.end(content, dismissalPolicy: .after(dismissalDate))
        }
    }

    static func showResult(
        update: @MainActor () async -> Void,
        pause: @MainActor () -> TimeInterval,
        end: @MainActor () async -> Void
    ) async {
        await update()
        try? await Task.sleep(nanoseconds: UInt64(pause() * 1_000_000_000))
        await end()
    }

    func dismissSent() async {
        let activity = sentActivity
        sentActivity = nil
        await activity?.end(nil, dismissalPolicy: .immediate)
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
