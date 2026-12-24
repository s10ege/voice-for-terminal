#if DEBUG
import Foundation

/// Temporary, for ticket 137: which process ran, with whose environment, and what it did to the Pairing.
enum LaunchTrace {
    static let path = "/tmp/vft137/app.log"

    static func log(_ message: String) {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd HH:mm:ss.SSS"
        let line = "\(formatter.string(from: Date())) APP[\(getpid())] \(message)\n"
        let descriptor = open(path, O_WRONLY | O_CREAT | O_APPEND, 0o644)
        guard descriptor >= 0 else { return }
        _ = line.withCString { write(descriptor, $0, strlen($0)) }
        close(descriptor)
    }

    static func logStart() {
        let env = ProcessInfo.processInfo.environment
        let own = env.keys.filter { $0.hasPrefix("VOICE_FOR_TERMINAL") || $0.hasPrefix("VFT") || $0.hasPrefix("XCT") }
        log("init cycle=\(env["VFT_CYCLE"] ?? "none") ppid=\(getppid()) env=\(own.sorted())")
    }
}
#endif
