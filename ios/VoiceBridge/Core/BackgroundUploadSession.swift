import Foundation

/// Metadata persisted in `URLSessionTask.taskDescription` so a background upload that
/// completes after iOS terminates and relaunches VoiceBridge can still clean up or keep
/// the recording file and update the Live Activity.
struct BackgroundUploadMetadata: Codable, Equatable, Sendable {
    let fileName: String
    let startedAt: Date
    let updateLiveActivity: Bool
}

/// Manages an out-of-process `URLSessionConfiguration.background` session for `POST /dictate`
/// uploads so long recordings (up to 5 minutes) started from the Lock Screen or Action Button
/// continue uploading and waiting for transcription after iOS's ~30-second background task
/// window expires.
@MainActor
final class BackgroundUploadSession: NSObject {
    static let shared = BackgroundUploadSession()
    static let sessionIdentifier = "\(Bundle.main.bundleIdentifier ?? "com.example.voicebridge").dictation-upload"

    typealias RecoveredUploadHandler = @MainActor (
        _ metadata: BackgroundUploadMetadata,
        _ result: Result<(Data, URLResponse), Error>
    ) async -> Void

    var onRecoveredUpload: RecoveredUploadHandler?

    private lazy var session: URLSession = {
        let configuration = URLSessionConfiguration.background(withIdentifier: Self.sessionIdentifier)
        configuration.isDiscretionary = false
        configuration.sessionSendsLaunchEvents = true
        configuration.waitsForConnectivity = false
        configuration.allowsCellularAccess = true
        configuration.timeoutIntervalForRequest = DictationClient.maxDictateTimeout
        configuration.timeoutIntervalForResource = DictationClient.maxDictateTimeout
        return URLSession(configuration: configuration, delegate: self, delegateQueue: .main)
    }()

    private var responseBuffers: [Int: Data] = [:]
    private var continuations: [Int: CheckedContinuation<(Data, URLResponse), Error>] = [:]
    private var backgroundCompletionHandler: (() -> Void)?
    private var sessionEventsFinished = false
    private var pendingPostUploadWork = 0

    override init() {
        super.init()
    }

    func attachBackgroundCompletionHandler(
        _ handler: @escaping () -> Void,
        reconnectSession: Bool = true
    ) {
        if reconnectSession {
            // Accessing `session` synchronously reconnects the background URLSession
            // before UIApplicationDelegate returns from handleEventsForBackgroundURLSession.
            _ = session
        }
        backgroundCompletionHandler = handler
        sessionEventsFinished = false
    }

    func beginPostUploadWork() {
        pendingPostUploadWork += 1
    }

    func endPostUploadWork() {
        if pendingPostUploadWork > 0 {
            pendingPostUploadWork -= 1
        }
        flushBackgroundCompletionHandlerIfReady()
    }

    func upload(
        for request: URLRequest,
        fromFile fileURL: URL,
        metadata: BackgroundUploadMetadata? = nil
    ) async throws -> (Data, URLResponse) {
        let task = session.uploadTask(with: request, fromFile: fileURL)
        if let metadata,
           let encoded = try? JSONEncoder().encode(metadata),
           let description = String(data: encoded, encoding: .utf8)
        {
            task.taskDescription = description
        }
        let taskID = task.taskIdentifier

        return try await withCheckedThrowingContinuation { continuation in
            responseBuffers[taskID] = Data()
            continuations[taskID] = continuation
            task.resume()
        }
    }

    func handleDidReceiveData(_ data: Data, taskIdentifier: Int) {
        var buffer = responseBuffers[taskIdentifier] ?? Data()
        buffer.append(data)
        responseBuffers[taskIdentifier] = buffer
    }

    func handleTaskCompleted(
        taskIdentifier: Int,
        taskDescription: String?,
        response: URLResponse?,
        error: Error?
    ) {
        let data = responseBuffers.removeValue(forKey: taskIdentifier) ?? Data()
        let result: Result<(Data, URLResponse), Error>
        if let error {
            result = .failure(error)
        } else if let response {
            result = .success((data, response))
        } else {
            result = .failure(DictationClientError.invalidResponse)
        }

        if let continuation = continuations.removeValue(forKey: taskIdentifier) {
            continuation.resume(with: result)
            return
        }

        guard let taskDescription,
              let raw = taskDescription.data(using: .utf8),
              let metadata = try? JSONDecoder().decode(BackgroundUploadMetadata.self, from: raw),
              let onRecoveredUpload
        else {
            return
        }

        beginPostUploadWork()
        Task { @MainActor [weak self] in
            defer { self?.endPostUploadWork() }
            await onRecoveredUpload(metadata, result)
        }
    }

    func handleDidFinishEvents() {
        sessionEventsFinished = true
        flushBackgroundCompletionHandlerIfReady()
    }

    private func flushBackgroundCompletionHandlerIfReady() {
        guard sessionEventsFinished, pendingPostUploadWork == 0 else { return }
        sessionEventsFinished = false
        if let handler = backgroundCompletionHandler {
            backgroundCompletionHandler = nil
            handler()
        }
    }
}

extension BackgroundUploadSession: URLSessionDataDelegate {
    nonisolated func urlSession(
        _ session: URLSession,
        dataTask: URLSessionDataTask,
        didReceive data: Data
    ) {
        let taskID = dataTask.taskIdentifier
        MainActor.assumeIsolated {
            self.handleDidReceiveData(data, taskIdentifier: taskID)
        }
    }

    nonisolated func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        didCompleteWithError error: Error?
    ) {
        let taskID = task.taskIdentifier
        let description = task.taskDescription
        let response = task.response
        MainActor.assumeIsolated {
            self.handleTaskCompleted(
                taskIdentifier: taskID,
                taskDescription: description,
                response: response,
                error: error
            )
        }
    }

    nonisolated func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        MainActor.assumeIsolated {
            self.handleDidFinishEvents()
        }
    }
}

/// Production `HTTPTransport` using `URLSession.shared` for fast foreground checks (`/health`)
/// and `BackgroundUploadSession` for file-based `/dictate` uploads that survive app suspension.
struct BackgroundDictationTransport: HTTPTransport {
    @MainActor
    static let shared = BackgroundDictationTransport(backgroundSession: .shared)

    let foregroundSession: URLSession
    let backgroundSession: BackgroundUploadSession

    var supportsBackgroundUploads: Bool { true }

    init(
        foregroundSession: URLSession = .shared,
        backgroundSession: BackgroundUploadSession
    ) {
        self.foregroundSession = foregroundSession
        self.backgroundSession = backgroundSession
    }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        try await foregroundSession.data(for: request)
    }

    func upload(
        for request: URLRequest,
        fromFile fileURL: URL,
        metadata: BackgroundUploadMetadata?
    ) async throws -> (Data, URLResponse) {
        try await backgroundSession.upload(for: request, fromFile: fileURL, metadata: metadata)
    }
}
