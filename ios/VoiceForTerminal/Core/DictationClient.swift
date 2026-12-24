import AVFoundation
import Foundation

protocol HTTPTransport: Sendable {
    func data(for request: URLRequest) async throws -> (Data, URLResponse)
}

struct URLSessionTransport: HTTPTransport {
    let session: URLSession

    init(session: URLSession = .shared) {
        self.session = session
    }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        let progress = UploadProgress()
        do {
            return try await session.data(for: request, delegate: progress)
        } catch {
            throw progress.explain(error, sending: request.httpBody)
        }
    }
}

/// How much of a Clip was sent. A URLError does not say, but only a Clip that was sent completely can
/// have been pasted. Also keeps every request on the address it was made for.
final class UploadProgress: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    private let lock = NSLock()
    private var sent: Int64 = 0
    private var total: Int64 = 0

    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        didSendBodyData bytesSent: Int64,
        totalBytesSent: Int64,
        totalBytesExpectedToSend: Int64
    ) {
        lock.withLock {
            sent = totalBytesSent
            total = totalBytesExpectedToSend
        }
    }

    /// The Receiver never redirects, so a redirect counts as its answer and is not followed.
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest
    ) async -> URLRequest? {
        nil
    }

    func explain(_ error: Error, sending body: Data?) -> Error {
        lock.withLock {
            if body != nil, sent == 0,
               (error as? URLError)?.code == .cancelled || error is CancellationError {
                return DictationClientError.noAnswer
            }
            // iOS reports progress late, but a connection can only be lost after it was made.
            let wasReached = sent > 0 || (error as? URLError)?.code == .networkConnectionLost
            guard body != nil, wasReached else { return error }
            return sent == 0 || sent < total ? DictationClientError.uploadInterrupted : DictationClientError.noAnswer
        }
    }
}

enum DictationClientError: Error, Equatable, LocalizedError {
    case invalidBaseURL
    case missingToken
    case emptyRecording
    case recordingTooLarge(byteCount: Int)
    case unauthorized
    case badRequest
    case transcriptionFailed
    case serverError(statusCode: Int)
    case invalidResponse
    case networkError(String)
    case uploadInterrupted
    case noAnswer
    case noWordsRecognised
    case notPasted(text: String)
    case certificateMismatch
    case notPairedReceiver
    case wrongToken
    case localNetworkUnreachable(tailscalePaired: Bool)

    var errorDescription: String? {
        switch self {
        case .invalidBaseURL:
            return "Invalid Receiver URL. Check Settings."
        case .missingToken:
            return "Missing bearer token. Check Settings."
        case .emptyRecording:
            return "Clip is empty."
        case .recordingTooLarge(let byteCount):
            let mb = Double(byteCount) / (1024.0 * 1024.0)
            return String(format: "Clip too large (%.1f MB, max 25 MB).", mb)
        case .unauthorized:
            return "Unauthorized (401). Check your bearer token."
        case .badRequest:
            return "Receiver rejected the clip (400)."
        case .transcriptionFailed:
            return "Receiver could not make a transcript (503)."
        case .serverError(let statusCode):
            return "Receiver error (HTTP \(statusCode))."
        case .invalidResponse:
            return "Unexpected response from Receiver."
        case .networkError(let detail):
            return "Cannot reach Receiver: \(detail)"
        case .uploadInterrupted:
            return "Connection lost while sending. The Clip did not fully reach your Receiver."
        case .noAnswer:
            return "No answer in time. The text may already be on your computer. Send Again does not paste it twice if your Receiver is up to date."
        case .noWordsRecognised:
            return "No words recognised, nothing pasted."
        case .notPasted(let text):
            return "Not pasted: \(text)"
        case .certificateMismatch:
            return "The device answering on this Wi-Fi is not the Receiver you paired with. Scan a new pairing code from your computer."
        case .notPairedReceiver:
            return "This is not your paired Receiver. Nothing was sent. Start the Receiver on your computer, or pair again."
        case .wrongToken:
            return "The bearer token does not fit this Receiver. Scan its pairing code again, or enter its token."
        case .localNetworkUnreachable(let tailscalePaired):
            if tailscalePaired {
                return "Can't reach your Receiver on Wi-Fi or over Tailscale. Check that your iPhone is on the same Wi-Fi as the computer, that the Wi-Fi allows devices to reach each other, that the computer is awake, and that Tailscale is connected on both."
            }
            return "Can't reach your Receiver. Check that your iPhone is on the same Wi-Fi as the computer, that the Wi-Fi allows devices to reach each other (guest and public networks often block this), that the computer is awake, and that Local Network access is on for /voice in iOS Settings."
        }
    }

    /// The reason kept with an Unsent Clip. Never put a Transcript in it.
    static func storedReason(for error: Error) -> String {
        if case DictationClientError.notPasted = error { return "Not pasted." }
        return error.localizedDescription
    }

    /// Never put a Transcript or a system error in a Lock Screen alert.
    static func liveActivityMessage(for error: Error, kept: Bool) -> String {
        let retry = kept ? " Open the app to send again." : ""
        switch error {
        case DictationClientError.unauthorized, DictationClientError.certificateMismatch:
            return "Not sent. Pair again in the app" + (kept ? ", then send again." : ".")
        case DictationClientError.notPairedReceiver:
            return "This is not your paired Receiver. Nothing was sent."
        case DictationClientError.recordingTooLarge:
            return "Not sent. The Clip is too large."
        case DictationClientError.transcriptionFailed:
            return "No Transcript made." + retry
        case DictationClientError.notPasted:
            return "Not pasted." + retry
        case DictationClientError.noWordsRecognised:
            return "No words recognised. Try a new Dictation."
        case DictationClientError.noAnswer:
            return "No answer in time. Check your computer" + (kept ? " before you send again." : ".")
        default:
            return "Not sent." + retry
        }
    }

    /// The receiver could not be reached at all, as opposed to answering with an error.
    var isConnectionFailure: Bool {
        switch self {
        case .networkError, .certificateMismatch:
            return true
        default:
            return false
        }
    }
}

struct DictationClient: Sendable {
    /// For the connection test in the app, where iOS may first ask for Local Network.
    static let connectionTest = DictationClient(pinnedTransport: {
        PinnedURLSessionTransport(expectedFingerprint: $0.fingerprint, waitsForLocalNetwork: true)
    })

    static let maxBodyBytes = 25 * 1024 * 1024
    static let defaultDictateTimeout: TimeInterval = 30
    static let maxDictateTimeout: TimeInterval = 600
    static let dictateTimeoutPerAudioSecond: TimeInterval = 2.0
    static let languageHeaderField = "X-Voice-For-Terminal-Language"
    static let clipIDHeaderField = "X-Voice-For-Terminal-Clip"
    private static let fallbackEstimatedBytesPerSecond: Double = 4_000.0

    private struct HealthResponse: Decodable {
        let ok: Bool
        /// Missing from an older Receiver.
        let answer: String?
    }

    private struct DictationResponse: Decodable {
        let text: String
        /// Missing from an older Receiver, and from one that has pasting switched off.
        let pasted: Bool?
    }

    /// How long the same-Wi-Fi receiver gets to answer before the Tailscale address is tried instead.
    static let localProbeTimeout: TimeInterval = 4

    private struct Route {
        let baseURL: URL
        let transport: HTTPTransport
        let path: ReceiverPath
    }

    private let transport: HTTPTransport
    private let pinnedTransport: @Sendable (LocalReceiver) -> HTTPTransport
    private let dictateTimeoutOverride: TimeInterval?

    /// `transport` reaches the Tailscale address; `pinnedTransport` makes the transport for the
    /// same-Wi-Fi receiver, which must accept only that laptop's certificate.
    init(
        transport: HTTPTransport = URLSessionTransport(),
        pinnedTransport: @escaping @Sendable (LocalReceiver) -> HTTPTransport = {
            PinnedURLSessionTransport(expectedFingerprint: $0.fingerprint)
        },
        dictateTimeout: TimeInterval? = nil
    ) {
        self.transport = transport
        self.pinnedTransport = pinnedTransport
        self.dictateTimeoutOverride = dictateTimeout
    }

    /// Scales the HTTP response timeout to the audio clip length so short clips fail promptly
    /// while 5-minute clips have room to transcribe on both GPU and CPU receivers.
    static func dictateTimeout(forAudioDuration duration: TimeInterval?) -> TimeInterval {
        guard let duration, duration.isFinite, duration > 0 else {
            return defaultDictateTimeout
        }
        let scaled = defaultDictateTimeout + duration * dictateTimeoutPerAudioSecond
        return min(maxDictateTimeout, max(defaultDictateTimeout, scaled))
    }

    static func audioDuration(at fileURL: URL) -> TimeInterval? {
        guard let player = try? AVAudioPlayer(contentsOf: fileURL),
              player.duration.isFinite,
              player.duration > 0
        else {
            return nil
        }
        return player.duration
    }

    func resolvedDictateTimeout(audioDuration: TimeInterval?, fileSize: Int? = nil) -> TimeInterval {
        if let dictateTimeoutOverride {
            return dictateTimeoutOverride
        }
        if let audioDuration, audioDuration.isFinite, audioDuration > 0 {
            return Self.dictateTimeout(forAudioDuration: audioDuration)
        }
        if let fileSize, fileSize > 0 {
            let estimatedDuration = Double(fileSize) / Self.fallbackEstimatedBytesPerSecond
            if estimatedDuration >= 1.0 {
                return Self.dictateTimeout(forAudioDuration: estimatedDuration)
            }
        }
        return Self.defaultDictateTimeout
    }

    static func makeHealthRequest(
        baseURL: URL,
        challenge: ReceiverChallenge,
        timeoutInterval: TimeInterval = 10
    ) -> URLRequest {
        var request = URLRequest(url: baseURL.appendingPathComponent("health"))
        request.httpMethod = "GET"
        request.setValue(challenge.value, forHTTPHeaderField: ReceiverChallenge.headerField)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.timeoutInterval = timeoutInterval
        return request
    }

    static func makeDictateRequest(
        baseURL: URL,
        token: String,
        audioData: Data,
        language: DictationLanguage = .auto,
        clipID: String? = nil,
        timeoutInterval: TimeInterval = defaultDictateTimeout
    ) throws -> URLRequest {
        let trimmedToken = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedToken.isEmpty else {
            throw DictationClientError.missingToken
        }
        guard !audioData.isEmpty else {
            throw DictationClientError.emptyRecording
        }
        guard audioData.count <= maxBodyBytes else {
            throw DictationClientError.recordingTooLarge(byteCount: audioData.count)
        }

        var request = URLRequest(url: baseURL.appendingPathComponent("dictate"))
        request.httpMethod = "POST"
        request.setValue("Bearer \(trimmedToken)", forHTTPHeaderField: "Authorization")
        request.setValue("audio/mp4", forHTTPHeaderField: "Content-Type")
        if let languageCode = language.headerValue {
            request.setValue(languageCode, forHTTPHeaderField: Self.languageHeaderField)
        }
        if let clipID {
            request.setValue(clipID, forHTTPHeaderField: Self.clipIDHeaderField)
        }
        request.httpBody = audioData
        request.timeoutInterval = timeoutInterval
        return request
    }

    /// Returns the answer to the challenge, if the Receiver gave one.
    static func mapHealthResponse(data: Data, response: URLResponse) throws -> String? {
        guard let http = response as? HTTPURLResponse else {
            throw DictationClientError.invalidResponse
        }
        guard http.statusCode == 200 else {
            throw DictationClientError.serverError(statusCode: http.statusCode)
        }
        guard let decoded = try? JSONDecoder().decode(HealthResponse.self, from: data), decoded.ok else {
            throw DictationClientError.invalidResponse
        }
        return decoded.answer
    }

    static func mapDictateResponse(data: Data, response: URLResponse) throws -> String {
        guard let http = response as? HTTPURLResponse else {
            throw DictationClientError.invalidResponse
        }
        switch http.statusCode {
        case 200:
            guard let decoded = try? JSONDecoder().decode(DictationResponse.self, from: data) else {
                throw DictationClientError.invalidResponse
            }
            guard !decoded.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                throw DictationClientError.noWordsRecognised
            }
            guard decoded.pasted != false else {
                throw DictationClientError.notPasted(text: decoded.text)
            }
            return decoded.text
        case 401:
            throw DictationClientError.unauthorized
        case 400:
            throw DictationClientError.badRequest
        case 503:
            throw DictationClientError.transcriptionFailed
        default:
            throw DictationClientError.serverError(statusCode: http.statusCode)
        }
    }

    /// Checks that a receiver answers `/health` and has the same token, trying the same-Wi-Fi address first
    /// and Tailscale second. Returns the path that worked.
    func checkHealth(endpoints: ReceiverEndpoints, token: PairedToken) async throws -> ReceiverPath {
        try await perform(on: endpoints, token: token, isConnectionTest: true) { $0.path }
    }

    func uploadAudioData(
        _ data: Data,
        endpoints: ReceiverEndpoints,
        token: PairedToken,
        language: DictationLanguage = .auto,
        clipID: String? = nil,
        audioDuration: TimeInterval? = nil
    ) async throws -> String {
        try await perform(on: endpoints, token: token) { route in
            try await uploadAudioData(
                data,
                baseURL: route.baseURL,
                transport: route.transport,
                token: token.value,
                language: language,
                clipID: clipID,
                audioDuration: audioDuration
            )
        }
    }

    /// Uploads the recording at `fileURL` once. Its file name is unique, so it tells the receiver when the
    /// same Clip comes again.
    /// Deletes the file on success; keeps the file on disk if upload fails or nothing was pasted.
    func uploadRecording(
        at fileURL: URL,
        endpoints: ReceiverEndpoints,
        token: PairedToken,
        language: DictationLanguage = .auto,
        audioDuration: TimeInterval? = nil,
        fileManager: FileManager = .default
    ) async throws -> String {
        let audioData: Data
        do {
            audioData = try Data(contentsOf: fileURL)
        } catch {
            throw DictationClientError.emptyRecording
        }

        let measuredDuration = audioDuration ?? Self.audioDuration(at: fileURL)
        let transcript = try await uploadAudioData(
            audioData,
            endpoints: endpoints,
            token: token,
            language: language,
            clipID: fileURL.lastPathComponent,
            audioDuration: measuredDuration
        )
        try? fileManager.removeItem(at: fileURL)
        return transcript
    }

    private func routes(for endpoints: ReceiverEndpoints) -> [Route] {
        var routes: [Route] = []
        if let local = endpoints.local {
            routes.append(Route(baseURL: local.baseURL, transport: pinnedTransport(local), path: .localNetwork))
        }
        if let tailscaleURL = endpoints.tailscaleURL {
            routes.append(Route(baseURL: tailscaleURL, transport: transport, path: .tailscale))
        }
        return routes
    }

    /// Runs `attempt` on the same-Wi-Fi route, then the Tailscale route. A `/health` check comes first on
    /// each route, and only "could not reach it" moves on to the next one: a receiver that answers with an
    /// error is the right laptop, and retrying elsewhere would not change the answer. Once the check is
    /// passed, the upload's outcome is final, so a laptop that may already have pasted the text never gets
    /// the same recording twice. Every request that carries the token goes through here.
    private func perform<Output>(
        on endpoints: ReceiverEndpoints,
        token: PairedToken,
        isConnectionTest: Bool = false,
        _ attempt: (Route) async throws -> Output
    ) async throws -> Output {
        let routes = routes(for: endpoints)
        guard !routes.isEmpty else {
            throw DictationClientError.invalidBaseURL
        }
        var failures: [DictationClientError] = []
        for route in routes {
            do {
                try await checkReceiver(
                    on: route,
                    token: token,
                    isConnectionTest: isConnectionTest,
                    timeoutInterval: healthTimeout(for: route, endpoints: endpoints)
                )
            } catch let error as DictationClientError where error.isConnectionFailure {
                failures.append(error)
                continue
            }
            return try await attempt(route)
        }
        throw Self.unreachableError(failures: failures, endpoints: endpoints)
    }

    private static func unreachableError(
        failures: [DictationClientError],
        endpoints: ReceiverEndpoints
    ) -> DictationClientError {
        guard endpoints.local != nil else {
            return failures.last ?? .invalidResponse
        }
        if endpoints.tailscaleURL == nil, failures.first == .certificateMismatch {
            return .certificateMismatch
        }
        return .localNetworkUnreachable(tailscalePaired: endpoints.tailscaleURL != nil)
    }

    /// Without a fallback the receiver gets the full health timeout: the first Wi-Fi connection can
    /// wait on the Local Network permission prompt.
    private func healthTimeout(for route: Route, endpoints: ReceiverEndpoints) -> TimeInterval {
        let hasFallback = route.path == .localNetwork && endpoints.tailscaleURL != nil
        return hasFallback ? Self.localProbeTimeout : 10
    }

    /// Checks `/health` without sending the token, and that the Receiver there is the paired one. A Receiver
    /// that has never given a right answer in this Pairing may be older than the check and passes without one.
    /// The connection test also reports a wrong answer.
    private func checkReceiver(
        on route: Route,
        token: PairedToken,
        isConnectionTest: Bool,
        timeoutInterval: TimeInterval
    ) async throws {
        let challenge = ReceiverChallenge()
        let request = Self.makeHealthRequest(
            baseURL: route.baseURL,
            challenge: challenge,
            timeoutInterval: timeoutInterval
        )
        let (data, response) = try await send(request, using: route.transport)
        let health = Result { try Self.mapHealthResponse(data: data, response: response) }
        let answer = try? health.get()
        if challenge.isAnswered(by: answer, from: route.baseURL, token: token.value) {
            await token.rememberAnswer()
        } else if token.wasAnswered {
            throw DictationClientError.notPairedReceiver
        } else if isConnectionTest, answer != nil {
            throw DictationClientError.wrongToken
        }
        _ = try health.get()
    }

    private func uploadAudioData(
        _ data: Data,
        baseURL: URL,
        transport: HTTPTransport,
        token: String,
        language: DictationLanguage,
        clipID: String?,
        audioDuration: TimeInterval?
    ) async throws -> String {
        let timeout = resolvedDictateTimeout(audioDuration: audioDuration, fileSize: data.count)
        let request = try Self.makeDictateRequest(
            baseURL: baseURL,
            token: token,
            audioData: data,
            language: language,
            clipID: clipID,
            timeoutInterval: timeout
        )
        let (responseData, response) = try await send(request, using: transport)
        return try Self.mapDictateResponse(data: responseData, response: response)
    }

    private func send(_ request: URLRequest, using transport: HTTPTransport) async throws -> (Data, URLResponse) {
        do {
            return try await transport.data(for: request)
        } catch CertificatePinningError.mismatch {
            throw DictationClientError.certificateMismatch
        } catch let error as DictationClientError {
            throw error
        } catch {
            throw DictationClientError.networkError(error.localizedDescription)
        }
    }
}
