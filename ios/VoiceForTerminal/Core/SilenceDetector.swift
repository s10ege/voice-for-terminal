import Foundation

/// Simple energy-based silence detector with initial no-speech timeout and a hard max duration cap.
struct SilenceDetector: Sendable {
    enum StopReason: Equatable, Sendable {
        case silenceAfterSpeech
        case noSpeechTimeout
        case maxDurationReached
        case interrupted
    }

    enum Decision: Equatable, Sendable {
        case continueRecording
        case stop(StopReason)
    }

    static let defaultSilenceThresholdDB: Float = -45.0
    static let defaultSilenceDuration: TimeInterval = 10.0
    static let defaultInitialNoSpeechTimeout: TimeInterval = 8.0
    static let defaultMaxDuration: TimeInterval = 300.0

    let silenceThresholdDB: Float
    let silenceDuration: TimeInterval
    let initialNoSpeechTimeout: TimeInterval
    let maxDuration: TimeInterval

    private(set) var hasDetectedSpeech: Bool = false
    private var startTime: TimeInterval?
    private var silenceStartTime: TimeInterval?

    init(
        silenceThresholdDB: Float = SilenceDetector.defaultSilenceThresholdDB,
        silenceDuration: TimeInterval = SilenceDetector.defaultSilenceDuration,
        initialNoSpeechTimeout: TimeInterval = SilenceDetector.defaultInitialNoSpeechTimeout,
        maxDuration: TimeInterval = SilenceDetector.defaultMaxDuration
    ) {
        self.silenceThresholdDB = silenceThresholdDB
        self.silenceDuration = silenceDuration
        self.initialNoSpeechTimeout = initialNoSpeechTimeout
        self.maxDuration = maxDuration
    }

    mutating func reset() {
        hasDetectedSpeech = false
        startTime = nil
        silenceStartTime = nil
    }

    mutating func processSample(powerDB: Float, at timestamp: TimeInterval) -> Decision {
        let origin: TimeInterval
        if let existing = startTime {
            origin = existing
        } else {
            startTime = timestamp
            origin = timestamp
        }

        let elapsed = max(0, timestamp - origin)
        if elapsed >= maxDuration {
            return .stop(.maxDurationReached)
        }

        if powerDB > silenceThresholdDB {
            hasDetectedSpeech = true
            silenceStartTime = nil
            return .continueRecording
        }

        if hasDetectedSpeech {
            if silenceStartTime == nil {
                silenceStartTime = timestamp
            }
            if let silenceStart = silenceStartTime, (timestamp - silenceStart) >= silenceDuration {
                return .stop(.silenceAfterSpeech)
            }
            return .continueRecording
        }

        if elapsed >= initialNoSpeechTimeout {
            return .stop(.noSpeechTimeout)
        }
        return .continueRecording
    }
}
