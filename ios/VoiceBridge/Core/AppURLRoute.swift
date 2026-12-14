import Foundation

/// Supported custom URL scheme routes for `voicebridge://`.
enum AppURLRoute: Equatable {
    case dictate
    case unsupported(URL)

    static let scheme = "voicebridge"
    static let dictateURL = URL(string: "voicebridge://dictate")!

    static func parse(_ url: URL) -> AppURLRoute {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              components.scheme?.lowercased() == Self.scheme
        else {
            return .unsupported(url)
        }

        let host = components.host?.lowercased() ?? ""
        let trimmedPath = components.path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))

        if host == "dictate" && trimmedPath.isEmpty {
            return .dictate
        }

        return .unsupported(url)
    }
}
