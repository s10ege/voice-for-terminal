import AVFoundation
import Foundation

protocol HTTPTransport: Sendable {
    var supportsBackgroundUploads: Bool { get }
    func data(for request: URLRequest) async throws -> (Data, URLResponse)
    func upload(
        for request: URLRequest,
        fromFile fileURL: URL,
        metadata: BackgroundUploadMetadata?
    ) async throws -> (Data, URLResponse)
}

extension HTTPTransport {
    var supportsBackgroundUploads: Bool { false }

    func upload(
        for request: URLRequest,
        fromFile fileURL: URL,
        metadata: BackgroundUploadMetadata?
    ) async throws -> (Data, URLResponse) {
        var requestWithBody = request
        if requestWithBody.httpBody == nil {
            requestWithBody.httpBody = try Data(contentsOf: fileURL)
        }
        return try await data(for: requestWithBody)
    }
}

struct URLSessionTransport: HTTPTransport {
    let session: URLSession

    init(session: URLSession = .shared) {
        self.session = session
    }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        try await session.data(for: request)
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

    var errorDescription: String? {
        switch self {
        case .invalidBaseURL:
            return "Invalid server URL. Check Settings."
        case .missingToken:
            return "Missing bearer token. Check Settings."
        case .emptyRecording:
            return "Recording is empty."
        case .recordingTooLarge(let byteCount):
            let mb = Double(byteCount) / (1024.0 * 1024.0)
            return String(format: "Recording too large (%.1f MB, max 25 MB).", mb)
        case .unauthorized:
            return "Unauthorized (401). Check your bearer token."
        case .badRequest:
            return "Server rejected the audio (400)."
        case .transcriptionFailed:
            return "Transcription failed on laptop (503)."
        case .serverError(let statusCode):
            return "Server error (HTTP \(statusCode))."
        case .invalidResponse:
            return "Unexpected response from server."
        case .networkError(let detail):
            return "Cannot reach laptop: \(detail)"
        }
    }
}

struct DictationClient: Sendable {
    static let maxBodyBytes = 25 * 1024 * 1024
    static let defaultDictateTimeout: TimeInterval = 30
    static let maxDictateTimeout: TimeInterval = 600
    static let dictateTimeoutPerAudioSecond: TimeInterval = 2.0
    static let languageHeaderField = "X-VoiceBridge-Language"
    private static let fallbackEstimatedBytesPerSecond: Double = 4_000.0

    private struct HealthResponse: Decodable {
        let ok: Bool
    }

    private struct DictationResponse: Decodable {
        let text: String
    }

    private let transport: HTTPTransport
    private let dictateTimeoutOverride: TimeInterval?

    var supportsBackgroundUploads: Bool {
        transport.supportsBackgroundUploads
    }

    init(
        transport: HTTPTransport = URLSessionTransport(),
        dictateTimeout: TimeInterval? = nil
    ) {
        self.transport = transport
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

    static func makeHealthRequest(baseURL: URL) -> URLRequest {
        var request = URLRequest(url: baseURL.appendingPathComponent("health"))
        request.httpMethod = "GET"
        request.timeoutInterval = 10
        return request
    }

    static func makeDictateUploadRequest(
        baseURL: URL,
        token: String,
        fileSize: Int,
        language: DictationLanguage = .auto,
        timeoutInterval: TimeInterval = defaultDictateTimeout
    ) throws -> URLRequest {
        let trimmedToken = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedToken.isEmpty else {
            throw DictationClientError.missingToken
        }
        guard fileSize > 0 else {
            throw DictationClientError.emptyRecording
        }
        guard fileSize <= maxBodyBytes else {
            throw DictationClientError.recordingTooLarge(byteCount: fileSize)
        }

        var request = URLRequest(url: baseURL.appendingPathComponent("dictate"))
        request.httpMethod = "POST"
        request.setValue("Bearer \(trimmedToken)", forHTTPHeaderField: "Authorization")
        request.setValue("audio/mp4", forHTTPHeaderField: "Content-Type")
        if let languageCode = language.headerValue {
            request.setValue(languageCode, forHTTPHeaderField: Self.languageHeaderField)
        }
        request.timeoutInterval = timeoutInterval
        return request
    }

    static func makeDictateRequest(
        baseURL: URL,
        token: String,
        audioData: Data,
        language: DictationLanguage = .auto,
        timeoutInterval: TimeInterval = defaultDictateTimeout
    ) throws -> URLRequest {
        var request = try makeDictateUploadRequest(
            baseURL: baseURL,
            token: token,
            fileSize: audioData.count,
            language: language,
            timeoutInterval: timeoutInterval
        )
        request.httpBody = audioData
        return request
    }

    static func mapHealthResponse(data: Data, response: URLResponse) throws {
        guard let http = response as? HTTPURLResponse else {
            throw DictationClientError.invalidResponse
        }
        guard http.statusCode == 200 else {
            throw DictationClientError.serverError(statusCode: http.statusCode)
        }
        guard let decoded = try? JSONDecoder().decode(HealthResponse.self, from: data), decoded.ok else {
            throw DictationClientError.invalidResponse
        }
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

    func checkHealth(baseURL: URL) async throws {
        let request = Self.makeHealthRequest(baseURL: baseURL)
        let (data, response): (Data, URLResponse)
        do {
            (data, response) = try await transport.data(for: request)
        } catch {
            throw DictationClientError.networkError(error.localizedDescription)
        }
        try Self.mapHealthResponse(data: data, response: response)
    }

    func uploadAudioData(
        _ data: Data,
        baseURL: URL,
        token: String,
        language: DictationLanguage = .auto,
        audioDuration: TimeInterval? = nil
    ) async throws -> String {
        let timeout = resolvedDictateTimeout(audioDuration: audioDuration, fileSize: data.count)
        let request = try Self.makeDictateRequest(
            baseURL: baseURL,
            token: token,
            audioData: data,
            language: language,
            timeoutInterval: timeout
        )
        let (responseData, response): (Data, URLResponse)
        do {
            (responseData, response) = try await transport.data(for: request)
        } catch {
            throw DictationClientError.networkError(error.localizedDescription)
        }
        return try Self.mapDictateResponse(data: responseData, response: response)
    }

    /// Uploads the recording at `fileURL` once.
    /// Deletes the file on success; keeps the file on disk if upload fails.
    func uploadRecording(
        at fileURL: URL,
        baseURL: URL,
        token: String,
        language: DictationLanguage = .auto,
        audioDuration: TimeInterval? = nil,
        backgroundMetadata: BackgroundUploadMetadata? = nil,
        fileManager: FileManager = .default
    ) async throws -> String {
        let fileSize: Int
        do {
            let attributes = try fileManager.attributesOfItem(atPath: fileURL.path)
            fileSize = (attributes[.size] as? NSNumber)?.intValue ?? 0
        } catch {
            throw DictationClientError.emptyRecording
        }

        let measuredDuration = audioDuration ?? Self.audioDuration(at: fileURL)
        let timeout = resolvedDictateTimeout(audioDuration: measuredDuration, fileSize: fileSize)
        let request = try Self.makeDictateUploadRequest(
            baseURL: baseURL,
            token: token,
            fileSize: fileSize,
            language: language,
            timeoutInterval: timeout
        )

        let (responseData, response): (Data, URLResponse)
        do {
            (responseData, response) = try await transport.upload(
                for: request,
                fromFile: fileURL,
                metadata: backgroundMetadata
            )
        } catch {
            throw DictationClientError.networkError(error.localizedDescription)
        }

        let transcript = try Self.mapDictateResponse(data: responseData, response: response)
        try? fileManager.removeItem(at: fileURL)
        return transcript
    }
}
