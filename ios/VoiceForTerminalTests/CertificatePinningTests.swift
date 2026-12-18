import Security
import XCTest
@testable import VoiceForTerminal

/// Two throwaway self-signed certificates made only for these tests (EC P-256, no relation to any real laptop).
final class CertificatePinningTests: XCTestCase {
    private static let certificateA = "MIIBfTCCASOgAwIBAgIUeHoVyEaxAxIwdmE1dFlI1I/B7VEwCgYIKoZIzj0EAwIwHTEbMBkGA1UEAwwSdmZ0LTZkNjhlYjU5LmxvY2FsMB4XDTI2MTIxNjIxMjIxOVoXDTM2MTIxNDIxMjIxOVowHTEbMBkGA1UEAwwSdmZ0LTZkNjhlYjU5LmxvY2FsMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAELrwXV4oXE6FKhOM8c8S7s0eSSzYSs4CFV+YOFcHyXPhGT7qLPvPi8RWgkDyYyZ9AlWl/ZR1JKSj41qY1/Km4YKNBMD8wKAYDVR0RBCEwH4ISdmZ0LTZkNjhlYjU5LmxvY2Fsgglsb2NhbGhvc3QwEwYDVR0lBAwwCgYIKwYBBQUHAwEwCgYIKoZIzj0EAwIDSAAwRQIgK8UWw2agFpxa/BELSy4YHarZ63Uv0sNIDp6KXafFFxUCIQDHJtncIdgt+r97shjGTbSS78pGyeygYg5nvngjfT3ViQ=="
    private static let fingerprintA = "25bed4a6be2e7cc3b43b8449ca1bffda81eeb9bf90c72b0f945af3a5085fe0ce"
    private static let certificateB = "MIIBfTCCASOgAwIBAgIUC7aGBCsObk1EPszlFO9dUow1Ji0wCgYIKoZIzj0EAwIwHTEbMBkGA1UEAwwSdmZ0LTY4MDU1MmQ0LmxvY2FsMB4XDTI2MTIxNjIxMjIxOVoXDTM2MTIxNDIxMjIxOVowHTEbMBkGA1UEAwwSdmZ0LTY4MDU1MmQ0LmxvY2FsMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEFB6GedYtfwqVlBgFXhq90JT0a8zisLnTK+5pYcRc+TxMV3XlFhKx1lWMf9+bhABIhQNcoK7dEe2qIJAPwlNMQaNBMD8wKAYDVR0RBCEwH4ISdmZ0LTY4MDU1MmQ0LmxvY2Fsgglsb2NhbGhvc3QwEwYDVR0lBAwwCgYIKwYBBQUHAwEwCgYIKoZIzj0EAwIDSAAwRQIhAPlOFqE9DzBhdQhugqOKWP9tYPYtzp7VfkIgDYXX9YyVAiBKiqAGaan47wy15GgBLiDaRyw85drumh69686y6CrygA=="
    private static let fingerprintB = "ed116efc4ddfc5e893f2d16c5e03fbd4cf445ca71a40ad70575c22ffe54fe38c"

    private func makeTrust(_ base64: String) throws -> SecTrust {
        let der = try XCTUnwrap(Data(base64Encoded: base64))
        let certificate = try XCTUnwrap(SecCertificateCreateWithData(nil, der as CFData))
        var trust: SecTrust?
        let status = SecTrustCreateWithCertificates(certificate, SecPolicyCreateBasicX509(), &trust)
        XCTAssertEqual(status, errSecSuccess)
        return try XCTUnwrap(trust)
    }

    func testFingerprintIsTheLowercaseSHA256OfTheDERCertificate() throws {
        let der = try XCTUnwrap(Data(base64Encoded: Self.certificateA))
        XCTAssertEqual(CertificatePin.fingerprint(ofDER: der), Self.fingerprintA)

        let other = try XCTUnwrap(Data(base64Encoded: Self.certificateB))
        XCTAssertEqual(CertificatePin.fingerprint(ofDER: other), Self.fingerprintB)
    }

    func testMatchingCertificateIsAccepted() throws {
        let trust = try makeTrust(Self.certificateA)
        XCTAssertTrue(CertificatePin.matches(trust, expectedFingerprint: Self.fingerprintA))
        XCTAssertTrue(CertificatePin.matches(trust, expectedFingerprint: Self.fingerprintA.uppercased()))
    }

    func testDifferentCertificateIsRejected() throws {
        let trust = try makeTrust(Self.certificateB)
        XCTAssertFalse(CertificatePin.matches(trust, expectedFingerprint: Self.fingerprintA))
        XCTAssertTrue(CertificatePin.matches(trust, expectedFingerprint: Self.fingerprintB))
    }

    func testMalformedExpectedFingerprintNeverMatches() throws {
        let trust = try makeTrust(Self.certificateA)
        XCTAssertFalse(CertificatePin.matches(trust, expectedFingerprint: ""))
        XCTAssertFalse(CertificatePin.matches(trust, expectedFingerprint: String(Self.fingerprintA.dropLast())))
    }
}
