# VoiceBridge for iOS

Lock-screen iPhone dictation client for [VoiceBridge](../README.md). Press the Action Button or a Lock Screen control to start recording without unlocking your iPhone or opening the app, stop speaking for ~2 seconds (or press again), and VoiceBridge uploads the audio over Tailscale to your laptop receiver.

## Requirements

- **iPhone running iOS 18.0 or later** (Action Button supported on iPhone 15 Pro and newer; Lock Screen and Control Center controls work on all iOS 18+ iPhones).
- **Tailscale** installed on your iPhone and connected to the same tailnet as your laptop, with `tailscale serve` exposing the laptop receiver over HTTPS (`https://<laptop>.<tailnet>.ts.net`).
- **Paid Apple Developer Program account ($99/year)** for automated TestFlight builds from GitHub Actions without a local Mac.
- *(Optional, only if building locally on macOS)* Xcode 26+ and [XcodeGen](https://github.com/yonaskolb/XcodeGen) (`brew install xcodegen`).

## How It Works

The project is defined purely as text in [project.yml](project.yml) (no hand-edited `.xcodeproj` checked into git) and builds two targets plus unit and UI tests:

- **`VoiceBridge` (App target):**
  - Records mono 16 kHz AAC (`.m4a`) via `AVAudioRecorder`.
  - Runs an energy-based silence detector (`SilenceDetector`) that auto-stops after ~2 seconds of silence once speech is detected.
  - Two limits apply on top of that: if no speech is detected within 8 seconds of the press, the recording is discarded with `No speech detected.` (so a stray press never sends silence, which Whisper can turn into invented text); a recording that reaches 120 seconds stops and is sent automatically.
  - Starts and updates a Live Activity (`Listening` with elapsed timer -> `Sending` -> `Sent` with transcript preview, then auto-dismisses; or shows a clear error on failure).
  - Uploads raw `.m4a` bytes to `POST /dictate` (`Content-Type: audio/mp4`, `Authorization: Bearer <token>`, 25 MB limit) using `URLSession` over standard HTTPS (no App Transport Security exceptions). Only `https://` receiver URLs are accepted; plain `http://` is allowed only for `localhost`, so the Simulator can reach a local receiver (iOS App Transport Security blocks plain `http://` to IP addresses such as `127.0.0.1`).
  - Never resends automatically (`POST /dictate` is not idempotent, so a resend could paste the text twice). The request fails if the laptop sends nothing for 20 seconds. If iOS's background time runs out first, the upload is cancelled and the error appears the next time the app runs. Either way the failed `.m4a` recording stays on disk so you can retry or discard it from Settings.
  - Stores the base URL in `UserDefaults` and the bearer token in the iOS Keychain with `kSecAttrAccessibleAfterFirstUnlock` so background lock-screen intents can read credentials while the phone is locked.
- **`VoiceBridgeWidget` (Widget Extension):**
  - Provides `DictationControlWidget` (`ControlWidget`) for the Lock Screen, Control Center, and Action Button, backed by `ToggleDictationIntent` (`AudioRecordingIntent`, `LiveActivityIntent`, `authenticationPolicy = .alwaysAllowed`).
  - Renders the Lock Screen and Dynamic Island Live Activity (`DictationLiveActivity`).

## Honest iOS Limits

- **One press on the iPhone is required.** iOS strictly blocks remote push notifications from starting the microphone, opening a dictation box, or running an `AudioRecordingIntent` on a locked iPhone. A laptop shortcut can optionally chime your phone, but the recording must be started from the phone: the Action Button or Lock Screen control, or, with `ntfy_click_url` set, tapping the notification to run the VoiceBridge Shortcut (see the [laptop shortcut setup](../README.md#5-optional-laptop-shortcut-ntfy-chime)).
- **Live Activity buttons are inactive while locked.** Apple disables interactive buttons inside Lock Screen Live Activities until unlocked. Stopping recording therefore happens automatically after ~2 seconds of silence, or by pressing the same Action Button / Lock Screen control a second time.
- **First-time microphone permission requires opening the app once.** iOS cannot display the microphone permission prompt while locked.

## Apple Developer & App Store Connect Setup (No Local Mac Needed)

No personal bundle IDs, team IDs, or signing credentials live in this repository (defaults in [Config/Base.xcconfig](Config/Base.xcconfig) use `com.example.voicebridge`).

### 1. Enroll and Register Identifiers

1. Enroll in the [Apple Developer Program](https://developer.apple.com/programs/).
2. In the [Apple Developer Portal](https://developer.apple.com/account/resources/identifiers/list), note your **Team ID** (Membership details, 10 characters).
3. Pick a unique reverse-DNS bundle identifier for your own copy, for example `com.yourname.voicebridge`.
4. Create two **App IDs** (no extra capabilities needed):
   - Main app: `com.yourname.voicebridge`
   - Widget extension: `com.yourname.voicebridge.widget`
5. In [App Store Connect](https://appstoreconnect.apple.com/) -> **Apps** -> `+` -> **New App**:
   - Platform: iOS
   - Bundle ID: select `com.yourname.voicebridge`
   - Name / SKU: any unique name and SKU for your personal TestFlight build.

### 2. Create an App Store Connect API Key

1. Go to **App Store Connect** -> **Users and Access** -> **Integrations** -> **App Store Connect API** -> **Team Keys** (Team-level key is required for automatic cloud signing).
2. Click `+` to generate a key with **App Manager** or **Admin** access.
3. Record:
   - **Issuer ID** (UUID shown at the top of the page)
   - **Key ID** (10-character ID next to the new key)
4. Download the private key file `AuthKey_<KeyID>.p8` (Apple only lets you download it once).

### 3. Add GitHub Actions Secrets

In your GitHub repository (or fork), go to **Settings** -> **Secrets and variables** -> **Actions** -> **New repository secret** and add all five secrets:

| Secret | Value |
| --- | --- |
| `APP_STORE_CONNECT_API_KEY_ID` | 10-character API Key ID |
| `APP_STORE_CONNECT_API_ISSUER_ID` | App Store Connect Issuer ID (UUID) |
| `APP_STORE_CONNECT_API_PRIVATE_KEY` | Full contents of `AuthKey_<KeyID>.p8` (including `-----BEGIN PRIVATE KEY-----` and `-----END PRIVATE KEY-----`) |
| `APPLE_TEAM_ID` | 10-character Apple Developer Team ID |
| `IOS_BUNDLE_ID` | Your unique bundle ID (e.g., `com.yourname.voicebridge`) |

> **Note on cloud-signing certificates:** The TestFlight workflow uses Xcode automatic cloud signing (`-allowProvisioningUpdates` with the API key) so you do not need to export `.p12` certificates. Because each ephemeral GitHub Actions runner starts with an empty keychain, Apple may create a new Distribution certificate per upload. If you upload frequently and hit Apple's certificate cap, revoke older unused API-generated certificates in the Apple Developer Portal.

## Installing via TestFlight

1. Once all five secrets are configured, push to `main` or manually trigger **Actions** -> **iOS** -> **Run workflow**.
   - If the secrets are not set yet, the `Build & Unit Tests` job still runs on every PR and push while the `Archive & Upload to TestFlight` job skips cleanly.
2. Wait for the `Archive & Upload to TestFlight` job to finish, then open **App Store Connect** -> **Apps** -> **VoiceBridge** -> **TestFlight**.
3. Wait a few minutes for Apple's build processing to complete, add yourself to an Internal Testing group, and install **TestFlight** from the iOS App Store on your iPhone.
4. Install **VoiceBridge** from TestFlight.

## First-Time App & Lock Screen Configuration

1. Open **VoiceBridge** once on your iPhone:
   - Enter your laptop receiver URL (`https://<laptop>.<tailnet>.ts.net`).
   - Enter your bearer token (saved in Keychain with `kSecAttrAccessibleAfterFirstUnlock`).
   - Tap **Test Connection** and verify it reports `Connected (/health ok)`.
   - Tap **Allow** next to **Microphone**.
   - Confirm **Live Activities** shows `Enabled` (if not, enable it in iOS **Settings** -> **Apps** -> **VoiceBridge** -> **Live Activities**).
2. Ensure iOS allows Lock Screen access in **Settings** -> **Face ID & Passcode** -> **Allow Access When Locked**:
   - **Control Center:** ON
   - **Lock Screen Widgets:** ON
   - **Live Activities:** ON
3. **Assign to the Action Button (iPhone 15 Pro and newer):**
   - Open iOS **Settings** -> **Action Button** -> swipe to **Controls** -> tap **Choose a Control** -> search for **VoiceBridge** -> select **Dictate**.
4. **Add to the Lock Screen:**
   - Touch and hold the Lock Screen -> **Customize** -> **Lock Screen**.
   - Tap `-` on one of the two bottom corner controls (flashlight or camera), tap `+`, search for **VoiceBridge**, and add **Dictate**.
   - Tap **Done**.
5. *(Optional)* Add **Dictate** to Control Center via the `+` button in Control Center.

## Local Development (macOS)

```bash
cp ios/Config/Local.xcconfig.example ios/Config/Local.xcconfig
# Edit ios/Config/Local.xcconfig with your Team ID and bundle ID
cd ios
xcodegen generate
open VoiceBridge.xcodeproj
```

## What CI Proves vs. Manual On-Device Checks

The GitHub Actions workflow ([.github/workflows/ios.yml](../.github/workflows/ios.yml)) runs on the `macos-26` runner with Xcode 26 (App Store Connect only accepts uploads built with Xcode 26 or later), generates the Xcode project with XcodeGen, compiles both the `VoiceBridge` app and `VoiceBridgeWidget` extension, and runs `VoiceBridgeTests` on an iOS 18+ Simulator:

- **Proven by CI unit tests:**
  - `SilenceDetectorTests`: energy threshold, ~2s post-speech silence auto-stop, speech resetting the silence clock, the default 8 s no-speech timeout and 120 s maximum length, reset behavior.
  - `DictationClientTests`: `GET /health` unauthenticated request, `POST /dictate` `Authorization: Bearer` header, `Content-Type: audio/mp4`, raw body, 25 MB limit, empty body rejection, status code mapping (`200`, `400`, `401`, `503`, `5xx`), no automatic resend after a timeout or `503`, file deletion on success, file retention on failure.
  - `SettingsStoreTests`: base URL normalization (https only, plain http only for `localhost`) and `UserDefaults` persistence, `isConfigured` gating, the pending recording reference surviving an app-update data-container move, and a real Keychain save/load round trip that reads back `kSecAttrAccessibleAfterFirstUnlock`.
- **Proven by the `simulator-demo` job** (manual **Run workflow** and pushes to `main` only): it starts `voicebridge-server` on the runner (CPU `tiny.en`, `--no-paste`, `http://localhost:8765`), and `DictationDemoUITests` drives a Debug build that sends the bundled `sample-dictation.m4a` clip instead of the microphone and shows the returned transcript. The job records the Simulator with `xcrun simctl io recordVideo`, uploads the video as the `simulator-demo-video` artifact, and checks that the Release build compiles without the Debug-only sample-clip code.

**The iOS Simulator cannot prove lock-screen behavior.** After installing your first TestFlight build on a real iPhone, run these manual checks:

1. **Settings & health check:** Enter your Tailscale HTTPS URL and token, tap **Test Connection**, confirm `Connected (/health ok)` with no ATS/TLS errors, and grant Microphone permission.
2. **Locked Action Button / Lock Screen control start:** Lock the iPhone (Face ID away from face), press the Action Button or Lock Screen **Dictate** control, and confirm the orange mic dot and `Listening` Live Activity with ticking timer appear without unlocking or opening the app.
3. **Auto-stop on silence & upload:** Speak a mixed Turkish + English prompt, pause for ~2 seconds, and confirm recording stops automatically, Live Activity transitions `Sending` -> `Sent` with transcript preview, text pastes into your laptop window, and the Live Activity auto-dismisses.
4. **Manual second-press stop:** Start recording while locked, speak, and press the Action Button / Lock Screen control a second time mid-sentence to verify immediate stop and upload.
5. **Failure retention & retry:** Stop the laptop receiver temporarily, dictate while locked, confirm the Live Activity displays a clear error within about 20 seconds, restart the laptop receiver, open VoiceBridge Settings, and verify **Retry Upload** sends the saved recording.
6. **Bad token error:** Temporarily set a wrong token, dictate, confirm the Live Activity shows `Unauthorized (401)` without losing the saved recording.
