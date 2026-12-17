import Foundation

/// Receiver address and bearer token read from the laptop's pairing QR code.
///
/// Version 2 (same Wi-Fi, optionally plus Tailscale):
/// `{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"<sha256 hex>","token":"<token>","ts":"https://<laptop>.<tailnet>.ts.net"}`
/// where `ts` is only present when Tailscale serve is set up. Version 1 (Tailscale only):
/// `{"v":1,"url":"https://<laptop>.<tailnet>.ts.net","token":"<token>"}`.
struct PairingRequest: CustomStringConvertible, CustomDebugStringConvertible {
    let token: String
    let local: LocalReceiver?
    let tailscaleURL: URL?

    private init(token: String, local: LocalReceiver?, tailscaleURL: URL?) {
        self.token = token
        self.local = local
        self.tailscaleURL = tailscaleURL
    }

    static let invalidCodeMessage = "That QR code is not a /voice for terminal pairing code."

    private struct Payload: Decodable {
        let v: Int
        let url: String?
        let host: String?
        let port: Int?
        let fp: String?
        let token: String?
        let ts: String?
    }

    static func parse(_ scannedCode: String) -> PairingRequest? {
        guard let payload = try? JSONDecoder().decode(Payload.self, from: Data(scannedCode.utf8)),
              let rawToken = payload.token
        else {
            return nil
        }
        let token = rawToken.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !token.isEmpty else {
            return nil
        }

        switch payload.v {
        case 1:
            guard let rawURL = payload.url, let url = SettingsStore.normalizeBaseURL(rawURL) else {
                return nil
            }
            return PairingRequest(token: token, local: nil, tailscaleURL: url)
        case 2:
            guard let host = payload.host,
                  let port = payload.port,
                  let fingerprint = payload.fp,
                  let local = LocalReceiver(host: host, port: port, fingerprint: fingerprint)
            else {
                return nil
            }
            var tailscaleURL: URL?
            if let rawTailscale = payload.ts {
                guard let url = SettingsStore.normalizeBaseURL(rawTailscale), url.scheme == "https" else {
                    return nil
                }
                tailscaleURL = url
            }
            return PairingRequest(token: token, local: local, tailscaleURL: tailscaleURL)
        default:
            return nil
        }
    }

    var displayServerAddress: String {
        var addresses: [String] = []
        if let local {
            addresses.append(local.displayAddress)
        }
        if let tailscaleURL {
            addresses.append(Self.displayAddress(of: tailscaleURL))
        }
        return addresses.joined(separator: " and ")
    }

    private static func displayAddress(of url: URL) -> String {
        guard let host = url.host() else {
            return url.absoluteString
        }
        if let port = url.port {
            return "\(host):\(port)"
        }
        return host
    }

    var description: String {
        "PairingRequest(local: \(local?.displayAddress ?? "none"), tailscale: \(tailscaleURL?.absoluteString ?? "none"), token: <redacted>)"
    }

    var debugDescription: String {
        description
    }
}
