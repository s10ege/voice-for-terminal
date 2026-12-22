#if DEBUG
import XCTest
@testable import VoiceForTerminal

final class SampleClipAudioRecorderTests: XCTestCase {
    func testDebugLaunchConfigurationRequiresSampleClipPath() {
        XCTAssertNil(DebugLaunchConfiguration(environment: [:]))
        XCTAssertNil(DebugLaunchConfiguration(environment: [
            "VOICE_FOR_TERMINAL_TEST_BASE_URL": "http://localhost:8765",
            "VOICE_FOR_TERMINAL_TEST_TOKEN": "demo-token",
            "VOICE_FOR_TERMINAL_TEST_TIMEOUT": "60",
        ]))
        XCTAssertNil(DebugLaunchConfiguration(environment: ["VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH": "   "]))
    }

    func testDebugLaunchConfigurationParsesEnvironment() {
        let config = DebugLaunchConfiguration(environment: [
            "VOICE_FOR_TERMINAL_TEST_BASE_URL": " http://localhost:8765 ",
            "VOICE_FOR_TERMINAL_TEST_TOKEN": " demo-token ",
            "VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH": "/tmp/clip.m4a",
            "VOICE_FOR_TERMINAL_TEST_TIMEOUT": "60",
        ])

        XCTAssertEqual(config?.baseURL, "http://localhost:8765")
        XCTAssertEqual(config?.token, "demo-token")
        XCTAssertEqual(config?.sampleClipURL.path, "/tmp/clip.m4a")
        XCTAssertEqual(config?.requestTimeout, 60)

        let clipOnly = DebugLaunchConfiguration(environment: [
            "VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH": "/tmp/clip.m4a",
            "VOICE_FOR_TERMINAL_TEST_TIMEOUT": "999",
        ])
        XCTAssertNil(clipOnly?.baseURL)
        XCTAssertNil(clipOnly?.token)
        XCTAssertNil(clipOnly?.requestTimeout)
    }

    @MainActor
    func testSampleClipRecorderCopiesClipAndTriggersAutoStop() async throws {
        let tempRoot = FileManager.default.temporaryDirectory
            .appendingPathComponent("voice-for-terminal-sample-tests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempRoot, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tempRoot) }

        let sourceClip = tempRoot.appendingPathComponent("source.m4a")
        let payload = Data([0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70])
        try payload.write(to: sourceClip)

        let recordingsDir = tempRoot.appendingPathComponent("Recordings", isDirectory: true)
        let recorder = SampleClipAudioRecorder(
            clipURL: sourceClip,
            autoStopDelay: 0.15,
            recordingsDirectory: recordingsDir
        )

        XCTAssertFalse(recorder.requiresMicrophonePermission)

        let autoStopFired = expectation(description: "autoStop fires with silenceAfterSpeech")
        let copiedURL = try recorder.startRecording { reason in
            XCTAssertEqual(reason, .silenceAfterSpeech)
            autoStopFired.fulfill()
        }

        XCTAssertNotEqual(copiedURL, sourceClip)
        XCTAssertEqual(try Data(contentsOf: copiedURL), payload)

        await fulfillment(of: [autoStopFired], timeout: 30.0)

        let stoppedURL = recorder.stopRecording()
        XCTAssertEqual(stoppedURL, copiedURL)
        XCTAssertTrue(FileManager.default.fileExists(atPath: sourceClip.path))
    }

    @MainActor
    func testSampleClipRecorderThrowsWhenClipMissing() {
        let missing = FileManager.default.temporaryDirectory
            .appendingPathComponent("does-not-exist-\(UUID().uuidString).m4a")
        let recorder = SampleClipAudioRecorder(clipURL: missing, autoStopDelay: 0.1)

        XCTAssertThrowsError(try recorder.startRecording { _ in }) { error in
            XCTAssertTrue(error is SampleClipAudioRecorderError)
        }
    }
}
#endif
