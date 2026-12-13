# VoiceBridge Privacy Policy

VoiceBridge does not collect, track, sell, or share personal data, analytics, telemetry, or crash reports. There are no developer-operated servers.

## Audio Recordings

- **Offline Mic Test:** Recordings made with the in-app Offline Mic Test stay strictly on your iPhone in temporary app storage and are deleted when discarded or replaced by a new test clip. Nothing leaves your device.
- **Dictation to Your Receiver:** When you enter your own receiver URL and bearer token, VoiceBridge uploads your `.m4a` recording directly over HTTPS to the receiver you configured (for example, your own laptop over Tailscale). The VoiceBridge developer never receives or has access to your audio or transcripts.
- **Temporary Retention on Failure:** Successful uploads delete the local `.m4a` recording immediately. If an upload fails, the recording stays in local app storage until you tap **Retry Upload** or **Discard Recording**.

## Local Data Stored on Your Device

- **Receiver URL and Pending Recording Filename:** Stored locally on your iPhone in `UserDefaults`.
- **Bearer Token:** Stored locally in the iOS Keychain (`kSecAttrAccessibleAfterFirstUnlock`) so Lock Screen dictation can authenticate while the device is locked.

## Permissions

- **Microphone:** Used only when you actively start dictation or run the Offline Mic Test.
- **Live Activities:** Used to display recording and upload status on the Lock Screen and Dynamic Island. Transcript previews shown in the Live Activity are marked privacy-sensitive so iOS hides them while your device is locked.

## Third-Party Services & Tracking

VoiceBridge includes no advertising frameworks, analytics SDKs, or third-party tracking. Its iOS privacy manifest (`ios/VoiceBridge/PrivacyInfo.xcprivacy`) declares `NSPrivacyTracking = false` and no collected data types.

## Questions

For help or privacy questions, see [Support](support.md) or open an issue at [github.com/s10ege/voicebridge/issues](https://github.com/s10ege/voicebridge/issues).
