# /voice for terminal Privacy Policy

/voice for terminal does not collect, track, sell, or share personal data, analytics, telemetry, or crash reports. There are no developer-operated servers.

## Audio Recordings

- **Offline Mic Test:** Recordings made with the in-app Offline Mic Test stay strictly on your iPhone in temporary app storage and are deleted when discarded, when replaced by a new test clip, or, if iOS closes /voice for terminal while a clip is kept, the next time you open /voice for terminal. Nothing leaves your device.
- **Dictation to Your Receiver:** When you scan or enter your own receiver URL and bearer token, /voice for terminal uploads your `.m4a` recording directly over HTTPS to the receiver you configured (your own computer, on your Wi-Fi or, optionally, over Tailscale). The /voice for terminal developer never receives or has access to your audio or transcripts.
- **Temporary Retention on Failure:** Successful uploads delete the local `.m4a` recording immediately. If an upload fails, the recording stays in local app storage until you tap **Send Again** or **Discard Clip**.

## Local Data Stored on Your Device

- **Receiver Address, Language Choice, and Pending Recording Details:** Stored locally on your iPhone in `UserDefaults`. The receiver address is your laptop's local name and port, its certificate fingerprint, and the optional Tailscale URL. Pending recording details are the file name of a recording kept after a failed upload and the language chosen when it was recorded.
- **Bearer Token:** Stored locally in the iOS Keychain (`kSecAttrAccessibleAfterFirstUnlock`) so Lock Screen dictation can authenticate while the device is locked.

## Permissions

- **Microphone:** Used only when you actively start dictation or run the Offline Mic Test.
- **Camera:** Used only to read the pairing QR code shown on your laptop after you tap **Scan Pairing Code**. /voice for terminal does not save or upload camera images.
- **Local Network:** Used only to connect to your own laptop on your Wi-Fi. iOS asks the first time the app connects. /voice for terminal does not scan or contact any other device.
- **Live Activities:** Used to display recording and upload status on the Lock Screen and Dynamic Island. After a successful upload, the Live Activity briefly shows a transcript preview. /voice for terminal marks that preview as privacy-sensitive for iOS to redact, but does not guarantee that iOS hides it while your device is locked.

## Third-Party Services & Tracking

/voice for terminal includes no advertising frameworks, analytics SDKs, or third-party tracking. Its iOS privacy manifest (`ios/VoiceForTerminal/PrivacyInfo.xcprivacy`) declares `NSPrivacyTracking = false` and no collected data types.

## Questions

For help or privacy questions, see [Support](support.md) or open an issue at [github.com/s10ege/voice-for-terminal/issues](https://github.com/s10ege/voice-for-terminal/issues).
