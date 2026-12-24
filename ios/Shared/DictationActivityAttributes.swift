import ActivityKit
import Foundation

struct DictationActivityAttributes: ActivityAttributes, Sendable {
    enum Phase: String, Codable, Hashable, Sendable {
        case listening
        case uploading
        case sent
        case failed
        case interrupted
    }

    struct ContentState: Codable, Hashable, Sendable {
        var phase: Phase
        var startedAt: Date
        var detail: String?

        var isDetailPrivacySensitive: Bool {
            phase == .sent
        }

        /// Read it from the `displayed` state, so an outdated activity has no button.
        var showsStopButton: Bool {
            phase == .listening
        }

        func displayed(isStale: Bool) -> ContentState {
            guard isStale, phase == .listening || phase == .uploading else { return self }
            return ContentState(phase: .interrupted, startedAt: startedAt, detail: nil)
        }

        static func listening(startedAt: Date = Date()) -> ContentState {
            ContentState(phase: .listening, startedAt: startedAt, detail: nil)
        }

        static func uploading(startedAt: Date) -> ContentState {
            ContentState(phase: .uploading, startedAt: startedAt, detail: "Sending to Receiver...")
        }

        static func sent(startedAt: Date, preview: String) -> ContentState {
            let trimmed = preview.trimmingCharacters(in: .whitespacesAndNewlines)
            let clipped = trimmed.count > 120 ? String(trimmed.prefix(117)) + "..." : trimmed
            return ContentState(
                phase: .sent,
                startedAt: startedAt,
                detail: clipped.isEmpty ? "Transcript sent" : clipped
            )
        }

        static func failed(startedAt: Date, message: String) -> ContentState {
            ContentState(phase: .failed, startedAt: startedAt, detail: message)
        }
    }

    let sessionID: String
}
