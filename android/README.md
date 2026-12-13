# VoiceBridge for Android

Native Kotlin client for Android 8.0+ (API 26), targeting API 36. It sends recordings to the same laptop receiver as the iOS client. No Google Play Services, Firebase, analytics, proprietary libraries, or store account are required.

## Install and pair

1. When an owner-signed Android APK is published, download it from [GitHub Releases](https://github.com/s10ege/voicebridge/releases). Allow your browser or file manager to install that APK. For updates through [Obtainium](https://github.com/ImranR98/Obtainium), add `https://github.com/s10ege/voicebridge` as a GitHub source and select the Android release APK. Updates must use the same signing key.
2. Follow the root README's laptop setup, including `tailscale serve`. Connect the phone to the same tailnet, then open VoiceBridge and enter the HTTPS server URL and shared bearer token. Keep these values outside this repository.
3. Save settings, grant microphone and notification permissions, and tap **Test connection**. Health checks verify reachability, not the token. Make a short dictation to check authentication and transcription.
4. Tap **Start dictation**, speak, then pause for two seconds. **Stop and send** finishes early. Eight seconds without speech cancels; two minutes is the recording cap. Android's microphone privacy toggle must be on.

The release workflow uploads an **unsigned** APK when signing secrets are absent. Android cannot install unsigned APKs; these are build artifacts for review or later owner signing, not Obtainium updates. CI also produces a test-only Debug APK in `android-test-apks`, signed with that runner's temporary debug key. No release key is created by this project.

## Quick Settings, widget and laptop notification

- Edit your Quick Settings tiles and drag **VoiceBridge** into the panel. Tapping it opens a recording activity that can show over the lock screen and turn the screen on. Android or an OEM may still require unlocking for permission prompts or access to Quick Settings. Configure and grant permissions once while unlocked first.
- Long-press the home screen, choose Widgets, and add the 1x1 **VoiceBridge** widget. Once microphone permission is granted, its tap directly starts the microphone foreground service using a foreground-service PendingIntent. Until then its tap opens settings to finish setup. If you revoke the microphone permission in system settings, open VoiceBridge once so the widget switches back to opening settings. Without saved settings, a tap ends with a failure notification.
- With a version of `voicebridge-notify` supporting tap links, set this in the laptop config outside git:

  ```toml
  ntfy_click_url = "voicebridge://dictate"
  ```

  A tap on the notification or its **Record** view action opens the recording activity. Use ntfy **view** actions. Broadcast actions pass through WorkManager and lose the user interaction needed to start a microphone service. Browser and web-page links do not start dictation; only apps such as ntfy can open this link.

The ongoing notification shows listening or sending state, with **Stop and send** while recording. It shows no transcript. When a dictation fails, a failure notification appears; tap it to open settings and retry. The next dictation clears it. Closing the recording screen leaves the foreground service running. Settings require unlocking and exclude screenshots/recents previews. No assistant/VoiceInteractionService integration is included.

## Retry and privacy

Before upload, each completed WAV is saved in private credential-encrypted storage as the unsent clip, replacing any older unsent clip, as on iOS. A successful response deletes it and keeps the last transcript in settings. After a failed upload, or if the process dies during upload, it stays until **Retry unsent recording** succeeds, **Discard recording** is confirmed, or the next completed recording replaces it. An unsent clip does not block new recordings. A capture with no speech is deleted. A process killed during capture can leave an incomplete scratch file, which the next recording replaces; it is never uploaded as a completed clip.

A retry can paste twice if the laptop already pasted but its response was lost. There is no automatic retry. The bearer token is AES-GCM encrypted using Android Keystore with no per-use biometric prompt. App data is available after the first device unlock following reboot; Android backups and device transfer of settings are disabled. Release builds require HTTPS and reject redirects. Debug builds permit HTTP for emulator-to-host integration. There is no certificate-validation bypass.

## Build and verification

All SDK installation, builds, lint, and emulator tests run in [Android Actions](../.github/workflows/android.yml). The pinned Gradle wrapper verifies its distribution checksum. Production uses only platform APIs and the FOSS Kotlin standard library; JUnit, JSON-java and AndroidX test libraries are test-only. With JDK 17 and the SDK already provisioned on a build machine:

```sh
./android/gradlew -p android testDebugUnitTest lintRelease assembleRelease
```

The workflow builds an unsigned release without credentials. On `main` push or manual `main` runs only, it signs in a separate step when all these owner-provided secrets exist: `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEYSTORE_ALIAS`, and `ANDROID_KEYSTORE_KEY_PASSWORD`. Pull-request and other branch builds never receive release signing secrets. Signing does not publish a GitHub Release or submit to a store.

The KVM emulator matrix covers API 26 and 36: setup through the UI, Keystore round-trip, health check, real microphone no-speech cancellation, and a licensed speech fixture sent through the real Android HTTP client to `voicebridge-server` with `tiny.en` on CPU and paste disabled. The fixture is bundled only in the test APK. The fixture upload exercises decoding and transcription, not speech through the emulator microphone. Physical-device checks remain for speech quality, locked-screen gestures, the Quick Settings shade and widget taps across OEMs, and battery management.

`AudioRecord` produces 16 kHz mono PCM16 WAV. This gives the silence detector direct PCM energy without codec variation, requires no encoder, and is at most 3,840,044 bytes for two minutes. The detector ports the Swift rules: strictly above -45 dBFS counts as speech, two seconds trailing silence, eight seconds initial no-speech, and a 120-second cap. A bounded partial wake lock keeps the job running with the screen off.

## F-Droid and IzzyOnDroid preparation

Fastlane metadata is in [`fastlane/metadata/android/en-US`](../fastlane/metadata/android/en-US/). The Gradle project has fixed SDK/plugin/library versions, standard Maven repositories, no embedded secrets, no proprietary runtime dependencies, and no signing requirement. A packager can run `assembleRelease` from `android/`. Submission, reproducibility verification across clean builders, and upstream-key signature verification are follow-up release work once the owner has created a stable signing key. This repo is not yet claiming a listing on either service.
