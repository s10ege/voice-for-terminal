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

    var isRetryable: Bool {
        switch self {
        case .networkError, .transcriptionFailed:
            return true
        case .serverError(let code):
            return code >= 500
        case .invalidBaseURL, .missingToken, .emptyRecording, .recordingTooLarge,
             .unauthorized, .badRequest, .invalidResponse:
            return false
        }
    }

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

    private struct HealthResponse: Decodable {
        let ok: Bool
    }

    private struct DictationResponse: Decodable {
        let text: String
    }

    private let transport: HTTPTransport
    private let retryDelaySeconds: TimeInterval

    init(
        transport: HTTPTransport = URLSessionTransport(),
        retryDelaySeconds: TimeInterval = 1.0
    ) {
        self.transport = transport
        self.retryDelaySeconds = retryDelaySeconds
    }

    static func makeHealthRequest(baseURL: URL) -> URLRequest {
        var request = URLRequest(url: baseURL.appendingPathComponent("health"))
        request.httpMethod = "GET"
        request.timeoutInterval = 10
        return request
    }

    static func makeDictateRequest(baseURL: URL, token: String, audioData: Data) throws -> URLRequest {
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
        request.httpBody = audioData
        request.timeoutInterval = 60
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

    func uploadAudioData(_ data: Data, baseURL: URL, token: String) async throws -> String {
        let request = try Self.makeDictateRequest(baseURL: baseURL, token: token, audioData: data)
        let (responseData, response): (Data, URLResponse)
        do {
            (responseData, response) = try await transport.data(for: request)
        } catch {
            throw DictationClientError.networkError(error.localizedDescription)
        }
        return try Self.mapDictateResponse(data: responseData, response: response)
    }

    /// Uploads the recording at `fileURL`. Retries once on transient errors.
    /// Deletes the file on success; keeps the file on disk if upload fails.
    func uploadRecording(
        at fileURL: URL,
        baseURL: URL,
        token: String,
        fileManager: FileManager = .default
    ) async throws -> String {
        let audioData: Data
        do {
            audioData = try Data(contentsOf: fileURL)
        } catch {
            throw DictationClientError.emptyRecording
        }

        let transcript: String
        do {
            transcript = try await uploadAudioData(audioData, baseURL: baseURL, token: token)
        } catch let firstError as DictationClientError where firstError.isRetryable {
            if retryDelaySeconds > 0 {
                try? await Task.sleep(nanoseconds: UInt64(retryDelaySeconds * 1_000_000_000))
            }
            transcript = try await uploadAudioData(audioData, baseURL: baseURL, token: token)
        }

        try? fileManager.removeItem(at: fileURL)
        return transcript
    }
}
