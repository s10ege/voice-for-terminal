# /voice for terminal for iOS

Lock-screen iPhone dictation client for [/voice for terminal](../README.md). Press the Action Button or a Lock Screen control to start recording without unlocking your iPhone or opening the app, stop speaking for ~10 seconds (or press again, or tap **Stop** in the Live Activity, to send immediately), and /voice for terminal uploads the audio to your laptop receiver over the **Same Wi-Fi** (default) or from **Anywhere (needs Tailscale)**.

App Store name: **/voice for terminal**. App Store subtitle: **Dictate wherever you type**. The iPhone home-screen label is **/voice**.

## Get the App

**TestFlight:** [join the early test](https://testflight.apple.com/join/PXwx12KZ). For installation steps and the upcoming **App Store** launch, see [Get the App](../README.md#get-the-app).

Then continue with [First-Time App & Lock Screen Configuration](#first-time-app--lock-screen-configuration).

## Requirements

- **iPhone running iOS 18.0 or later** (Action Button supported on iPhone 15 Pro and newer; Lock Screen and Control Center controls work on all iOS 18+ iPhones).
- **Same Wi-Fi** (default, nothing extra to install): your iPhone and laptop are on the same Wi-Fi. The app finds the laptop by name, so a changed IP address needs no new pairing, and it trusts only the laptop certificate from the pairing code. iOS asks once for **Local Network** access; allow it.
- **Anywhere (needs Tailscale)**, only to dictate away from that Wi-Fi or on a network that blocks device-to-device traffic (guest and public Wi-Fi often do). Install Tailscale on your iPhone and computer, sign in to the same Tailscale account on both, enable **MagicDNS** and **HTTPS Certificates** in the Tailscale admin console, and run the Receiver install command again (on Windows, do the administrator step in [Receiver Setup (Windows)](../README.md#receiver-setup-windows) and type `voice-qr` instead) so the new Pairing QR code includes the Tailscale URL (`https://<computer>.<tailnet>.ts.net`).
- **Apple Account:** a free one is enough to install from TestFlight or the App Store. A paid Apple Developer Program membership is required only to distribute your own build.
- *(Optional, only if building locally on macOS)* Xcode 26+ and [XcodeGen](https://github.com/yonaskolb/XcodeGen) (`brew install xcodegen`).

## How It Works

The project is defined purely as text in [project.yml](project.yml) (no hand-edited `.xcodeproj` checked into git) and builds two targets plus unit and UI tests:

- **`VoiceForTerminal` (App target):**
  - Records mono 16 kHz AAC (`.m4a`) via `AVAudioRecorder`, either from the Lock Screen / Control Center / Action Button, via the `voice-for-terminal://dictate` deep link, or directly from the in-app **Dictation** section.
  - Intent starts use `.playAndRecord` with `.mixWithOthers` and `.allowBluetoothA2DP`: other apps keep playing, also on Bluetooth headphones, and the microphone of Bluetooth headphones is not used. Music from the iPhone itself can be heard in the Clip and can keep the pause from being noticed, so stop such a Dictation yourself. In-app starts, deep links and the Offline Mic Test keep `.record` with no options. All paths keep the same recorder settings. Every failed capture start attempts session deactivation, including category or activation failures. When only the recorder refuses (`record()` returns `false`), a Dictation is started once more after 0.3 seconds, from the beginning and never a third time; a refusal with a number and the Offline Mic Test are not tried again.
  - Handles the `voice-for-terminal://dictate` custom URL scheme so tapping a laptop `ntfy` notification opens /voice for terminal and starts the same in-app dictation flow immediately (ignoring duplicate opens while recording, saying so [during a send](#when-a-dictation-stops), and showing a clear message for unknown paths or missing server configuration).
  - Pairs with the laptop through an in-app QR scanner (**Scan Pairing Code**, VisionKit `DataScannerViewController`). Camera permission is requested only when you tap the button, and the camera is used only to read the pairing code. /voice for terminal shows the server host for confirmation, saves the URL and Keychain token only after you tap **Save & Test**, and then runs the `/health` connection test. The token is never logged or displayed. See [Pairing QR Code](#pairing-qr-code).
  - Registers `ToggleDictationIntent` via `AppShortcutsProvider` (`VoiceForTerminalShortcuts`) so **Start Dictation** appears automatically in Siri, Spotlight, the Shortcuts app, and the Action Button picker after install with no user setup.
  - Includes an **Offline Mic Test** (no receiver required) that records with the real microphone and `SilenceDetector`, displays live input level and duration, and plays the clip back locally. It keeps the screen awake while it records and says when leaving the app stopped it.
  - Runs an energy-based silence detector (`SilenceDetector`) that auto-stops after ~10 seconds of silence once speech is detected.
  - Two limits apply on top of that: if no speech is detected within 8 seconds of the press, the recording is discarded with `No speech detected.` (so a stray press never sends silence, which Whisper can turn into invented text); a recording that reaches 5 minutes (300 seconds) stops and is sent automatically.
  - Implements the [screen-awake and background recording behavior](../README.md) using `UIApplication.isIdleTimerDisabled`, restoring its previous value when recording ends. Scene transitions preserve the shared audio session during dictation.
  - Starts and updates a Live Activity (`Recording` with elapsed timer and a **Stop** button -> `Sending` -> `Sent` with a `.privacySensitive()` transcript preview, then auto-dismisses; or shows a clear error on failure). While another app is in front, a result stays in the Dynamic Island for about 4 seconds, because iOS removes an ended Live Activity from there at once.
  - Uploads raw `.m4a` bytes to `POST /dictate` (`Content-Type: audio/mp4`, `Authorization: Bearer <token>`, optional `X-Voice-For-Terminal-Language` set to `tr` or `en` when Turkish or English is chosen and omitted for `Auto`, the Clip's file name as its id in `X-Voice-For-Terminal-Clip`, 25 MB limit) using a foreground `URLSession` over standard HTTPS (no App Transport Security exceptions), wrapped in a `UIBackgroundTask` (`UIApplication.beginBackgroundTask` / `endBackgroundTask`) so uploads triggered while locked or backgrounded receive iOS background execution time to finish. It tries the paired laptop on the same Wi-Fi first, over HTTPS pinned to the certificate fingerprint from the pairing code, and then the optional Tailscale URL (see [how the app connects](../README.md#pairing-payload)). Before each upload it sends `GET /health` with a new random value and without the token, and checks the answer; see [Paired Receiver check](../README.md#paired-receiver-check). Redirects are not followed. Only `https://` Tailscale or manually entered URLs are accepted; plain `http://` is allowed only for `localhost`, so the Simulator can reach a local receiver (iOS App Transport Security blocks plain `http://` to IP addresses such as `127.0.0.1`).
  - Never resends automatically: a late paste would go into whatever window is in front by then, and a Receiver older than the Clip id would paste the text twice. **Send Again** sends the same Clip id, so an up-to-date Receiver [pastes the Clip at most once](../README.md#one-clip-one-paste). The response timeout scales with clip length (30 seconds base plus 2 seconds per second of audio, up to 10 minutes for a 5-minute clip). If an upload fails, times out, or iOS's background execution time expires before transcription finishes (about 30 seconds on a locked iPhone), the app closes the connection, and the Receiver does not paste a Transcript that is not ready yet. The `.m4a` recording stays on disk as an Unsent Clip so you can retry or discard it manually from Settings; **Send Again** then pastes the finished text at once. The recording also stays when the Receiver answers that it could not paste (`Not pasted`, with the text in the app but not on the Lock Screen) or that there were no words (`No words recognised, nothing pasted.`).
  - Says what is known when no answer comes: `Cannot reach Receiver` only for a connection failure before any of the Clip was sent, `Connection lost while sending` if only a part of it was or an open connection was lost before iOS reported progress, and `No answer in time. The text may already be on your computer.` if all of it was or iOS cancelled the upload before reporting progress. Every Unsent Clip is listed in Settings, each with **Send Again** and **Discard Clip**, and a new dictation never replaces or deletes an earlier one, even if the new upload fails or the app closes in the middle of it. Every unsent recording is kept for up to 1 hour, across an app restart, and then deleted (file and list entry) the next time the app runs: at launch, when Settings opens or the app returns to the foreground, when a dictation or retry starts, and when an upload ends. An expired clip is never sent. A recording cut off before its upload starts, because the app was closed while recording, never becomes an Unsent Clip; its file is deleted at the next launch with the phone unlocked. A retry uses the language chosen when the clip was recorded, even if the picker has changed since; a clip saved by a version without the language choice retries with `Auto`.
  - Stores the paired same-Wi-Fi receiver (local name, port and certificate fingerprint), the Tailscale base URL, whether the Receiver of this Pairing has given the right answer before, and language choice in `UserDefaults` and the bearer token in the iOS Keychain with `kSecAttrAccessibleAfterFirstUnlock` so background lock-screen intents can read credentials while the phone is locked.
- **`VoiceForTerminalWidget` (Widget Extension):**
  - Provides `DictationControlWidget` (`ControlWidget`) for the Lock Screen, Control Center, and Action Button, backed by `ToggleDictationIntent` (`AudioRecordingIntent`, `LiveActivityIntent`, `authenticationPolicy = .alwaysAllowed`).
  - Provides `DictationLockScreenWidget`, a round Lock Screen widget (`accessoryCircular`) with a button for `ToggleDictationFromWidgetIntent`, which does the same as `ToggleDictationIntent`: a tap during `Recording` stops and sends, and a tap during a send says so. iOS runs it only after Face ID or the passcode. A failed start is shown in a Live Activity; when Live Activities are off, only the app shows the reason.
    - **What iOS does with a tap:** either of two things has been seen on one real iPhone: a tap recorded without opening the app, and a later one the same day opened the app. A tap on the button should record without opening the app. For a tap that does not reach the button, iOS [opens the app](https://developer.apple.com/documentation/widgetkit/linking-to-specific-app-scenes-from-your-widget-or-live-activity), and then the app records at once, through the widget's link `voice-for-terminal://dictate?from=widget`. During `Recording` that link only shows the app and does not stop. Apple's documentation does not say whether a widget button, unlike a control, may always start the microphone in the background, and the Simulator cannot show it.
    - The button fills the whole widget, and the system background is behind it, not in its label.
    - If one tap runs the button and also opens the app, the two count as one: what arrives second within 3 seconds neither stops the recording that the tap started nor starts one after the tap stopped it. If the button's start fails while the app opens, the app starts instead.
    - `DictationWidgetTap.current` can switch the button off, so that every tap opens the app.
  - Renders the Lock Screen and Dynamic Island Live Activity (`DictationLiveActivity`). During `Recording`, all of it on the Lock Screen is one button for `StopDictationIntent`, which can only stop and send; the red **Stop** shows what a tap does. As a `LiveActivityIntent` it [runs in the app's process](https://developer.apple.com/documentation/widgetkit/adding-interactivity-to-widgets-and-live-activities). A tap during `Sending` does nothing, and a tap on `Sent` takes the result away; both use `DismissSentDictationIntent`, because iOS opens the app for a tap that no button takes. `Failed` and `Interrupted` have no button, so a tap opens the app. In the expanded Dynamic Island the title, the timer and the lower part react in the same way; a tap between them opens the app. The compact Dynamic Island [always opens the app](https://developer.apple.com/documentation/activitykit/displaying-live-data-with-live-activities).

## When a Dictation stops

- After a restart, unlock the iPhone once before using a Trigger. If a press cannot start a Dictation, check the reason under **Dictation** in the app. The app also gives iOS the reason and shows it briefly on the Lock Screen when Live Activities are available.
- A start from outside the app that iOS refuses with `cannotInterruptOthers` or `cannotStartRecording` says `iOS did not allow the microphone from the Lock Screen. Open the app and start there.` Only `insufficientPriority` and `isBusy` say `Another app or a call is using the microphone. Try again afterwards.` When the recorder refuses such a start twice without a reason, the text is `The microphone did not start. Open the app and start there.` Everything else, and every such refusal of an in-app start, says `Unable to start microphone recording. End calls, close other apps that use the microphone and try again.` The Offline Mic Test uses the same texts. For a failed microphone start, **Dictation** also shows a small, VoiceOver-readable [code](#the-code-of-a-failed-start). The code stays inside the app and clears with the next start or a different error; it never enters the intent error or Live Activity.
- A tap anywhere on the Live Activity on the Lock Screen during `Recording` stops and sends, like a second press, and does not open the app. A second or late tap starts nothing and sends nothing again.
- A press during a send, including **Send Again**, says `Still sending the last Clip. Press again when it is done.` It does not queue another Dictation.
- Eight seconds without speech discards the Clip. Both **Last Dictation** and the Live Activity say `No speech detected.`
- If a call, Siri, an alarm or an audio reset interrupts recording, the app tries to send what it recorded. On success, **Last Dictation** says `Interrupted, sent what was recorded.` before the Transcript. The Lock Screen shows `Interrupted` for up to 15 minutes, or until the next Dictation starts. If another app or a call is using the microphone, try again afterwards.
- A recording that reaches 5 minutes stops and is sent. On success, **Last Dictation** says `Stopped after 5 minutes, sent what was recorded.` before the Transcript. The Lock Screen shows the same message under `Interrupted`, without a sound, for up to 15 minutes, or until the next Dictation starts.
- If the app closes unexpectedly, a stale Live Activity shows `Interrupted` without a timer. Recording becomes stale after 5 minutes 15 seconds and sending after 10 minutes 30 seconds. Launching the app clears leftover activities.
- If sending fails, the app asks iOS to light the screen and play the default Live Activity alert sound. It asks to keep the message visible for 15 minutes, or until the last Unsent Clip is sent or discarded. Check **Last Dictation** for details and **Unsent Clips** for **Send Again**. Each Unsent Clip keeps the reason without the Transcript, also after iOS closed the app. The Lock Screen message says what happened to the Clip:
  - Receiver not reached, connection lost while sending, or another error: `Not sent. Open the app to send again.`
  - Bearer token refused or wrong certificate: `Not sent. Pair again in the app, then send again.`
  - Right answer of the paired Receiver missing, also while it is stopped behind Tailscale: `This is not your paired Receiver. Nothing was sent.` The app adds: `Start the Receiver on your computer, or pair again.`
  - Clip over 25 MB: `Not sent. The Clip is too large.`
  - Receiver could not make a Transcript: `No Transcript made. Open the app to send again.`
  - Receiver could not paste: `Not pasted. Open the app to send again.`
  - No speech in the Clip: `No words recognised. Try a new Dictation.`
  - No answer: `No answer in time. Check your computer before you send again.`
  - If the Clip is no longer on the iPhone, the message leaves out the hint to send again.

## The Code of a Failed Start

For example `Code: AVAudioRecorder control-back-N0-P0-M1-F1-T2`. The app sends it nowhere, and it holds no names of other apps. In `N`, `P`, `M` and `F`, 1 means yes and 0 means no.

| Part | Meaning |
| --- | --- |
| `AVAudioRecorder` | The recorder said no and iOS gave no reason. `AVAudioSession` with a number is a refusal by the audio session. Any other name is the system's own error. |
| `control` | Where the start came from. `control`: Lock Screen control, Control Center, Action Button, Shortcuts or Siri; iOS does not tell the app which. `widget`: the button in the round widget. `widgetlink`: the round widget, when iOS opened the app. `link`: a tapped notification or another link. `app`: the button in the app. The Live Activity can only stop. |
| `back` | The app at that moment: `front`, `back` (in the background) or `between` (just coming or going). |
| `N0` | New: 1 if iOS launched the app less than 10 seconds before, 0 if it was already there, also asleep. |
| `P0` | Playing: 1 if another app was playing audio before the start. |
| `M1` | Microphone: 1 if iOS reported an audio input. |
| `F1` | File: 1 if the file for the Clip was created. Only after `AVAudioRecorder`. |
| `T2` | Try: the first or the second. A second try happens only after the recorder said no to the first, so a number with `T2` belongs to the second. |

## Pairing QR Code

The laptop's `voice-qr` command shows a QR code whose text is plain JSON, not a URL, so no other app can register to receive the token. The payload fields (version 2, and version 1 still accepted) are defined in the main README's [Pairing Payload](../README.md#pairing-payload) section. A version 1 `url` follows the same rules as manual entry: `https://` only (plain `http://` only for `localhost`), with no user name, password, query or fragment. The optional version 2 `ts` URL must be `https://`. Unknown extra keys are ignored.

Anything else shows `That QR code is not a /voice for terminal pairing code.` and saves nothing.

## Honest iOS Limits

- **One press on the iPhone is required.** iOS strictly blocks remote push notifications from starting the microphone, opening a dictation box, or running an `AudioRecordingIntent` on a locked iPhone. A laptop shortcut can optionally chime your phone, but the recording must be started from the phone: the Action Button, Lock Screen control or widget, or tapping the notification (`ntfy_click_url` defaults to `"voice-for-terminal://dictate"`) to open /voice for terminal and start in-app dictation (see the [laptop nudge Trigger setup](../README.md#5-optional-laptop-nudge-trigger-ntfy-chime)).
- **System triggers are chosen by the user once.** iOS does not provide an API or permission for an app to create Shortcuts, assign the Action Button or Back Tap, or add Lock Screen / Control Center controls on the user's behalf. /voice for terminal registers its Control and App Shortcut automatically on install, and the user makes the one-time placement choice in iOS Settings, Lock Screen customization, or Control Center.
- **Stopping by hand can need Face ID or the passcode.** Apple keeps [buttons in Live Activities](https://developer.apple.com/documentation/widgetkit/adding-interactivity-to-widgets-and-live-activities) inactive on a locked iPhone until you authenticate, so a tap can ask first; it does not open the app. The app itself asks for no authentication. The Action Button and the Lock Screen control are set to [run while locked](https://developer.apple.com/documentation/appintents/intentauthenticationpolicy), but iOS may still ask when you press them again during a recording. A pause of ~10 seconds stops and sends without a tap.
- **First-time microphone permission requires opening the app once.** iOS cannot display the microphone permission prompt while locked.

## Apple Developer & App Store Connect Setup (No Local Mac Needed)

No personal bundle IDs, team IDs, or signing credentials live in this repository (defaults in [Config/Base.xcconfig](Config/Base.xcconfig) use `com.example.voice-for-terminal`).

### 1. Enroll and Register Identifiers

1. Enroll in the [Apple Developer Program](https://developer.apple.com/programs/).
2. In the [Apple Developer Portal](https://developer.apple.com/account/resources/identifiers/list), note your **Team ID** (Membership details, 10 characters).
3. Pick a unique reverse-DNS bundle identifier for your own copy, for example `com.yourname.voice-for-terminal`.
4. Create two **App IDs** (no extra capabilities needed):
   - Main app: `com.yourname.voice-for-terminal`
   - Widget extension: `com.yourname.voice-for-terminal.widget`
5. In [App Store Connect](https://appstoreconnect.apple.com/) -> **Apps** -> `+` -> **New App**:
   - Platform: iOS
   - Bundle ID: select `com.yourname.voice-for-terminal`
   - Name: `/voice for terminal`.
   - Subtitle: `Dictate wherever you type`.
   - SKU: choose a unique SKU for your build.

### 2. Create an App Store Connect API Key

1. Go to **App Store Connect** -> **Users and Access** -> **Integrations** -> **App Store Connect API** -> **Team Keys** (a team key is required to create provisioning profiles).
2. Click `+` to generate a key with **App Manager** or **Admin** access.
3. Record:
   - **Issuer ID** (UUID shown at the top of the page)
   - **Key ID** (10-character ID next to the new key)
4. Download the private key file `AuthKey_<KeyID>.p8` (Apple only lets you download it once).

### 3. Add GitHub Actions Secrets

In your GitHub repository (or fork), go to **Settings** -> **Secrets and variables** -> **Actions** -> **New repository secret** and add these five secrets (section 4 adds two more):

| Secret | Value |
| --- | --- |
| `APP_STORE_CONNECT_API_KEY_ID` | 10-character API Key ID |
| `APP_STORE_CONNECT_API_ISSUER_ID` | App Store Connect Issuer ID (UUID) |
| `APP_STORE_CONNECT_API_PRIVATE_KEY` | Full contents of `AuthKey_<KeyID>.p8` (including `-----BEGIN PRIVATE KEY-----` and `-----END PRIVATE KEY-----`) |
| `APPLE_TEAM_ID` | 10-character Apple Developer Team ID |
| `IOS_BUNDLE_ID` | Your unique bundle ID (e.g., `com.yourname.voice-for-terminal`) |

### 4. Add an Apple Distribution Certificate

CI signs the app and the widget extension for App Store distribution with one Apple Distribution certificate that you create once and store in two more secrets. No registered iPhone and no development profile is needed. These two secrets are the standard setup for repeated CI uploads: without them the upload job is skipped. The paid Developer membership is still required to upload.

You can create the certificate on Linux without a Mac:

1. In a private directory **outside this repository**, create a private key and certificate signing request (CSR). OpenSSL prompts are local; never commit the key or upload it to an issue or PR.

   ```bash
   umask 077
   openssl req -new -newkey rsa:2048 -nodes \
     -keyout distribution.key -out distribution.csr \
     -subj "/CN=voice-for-terminal CI"
   ```

2. In [Apple Developer -> Certificates](https://developer.apple.com/account/resources/certificates/list), choose **+ -> Apple Distribution**, upload `distribution.csr`, and download the resulting `.cer` as `distribution.cer`. This requires an account role allowed to create distribution certificates. If the team has reached its limit, coordinate with its owner before revoking a certificate used elsewhere.
3. Convert Apple's DER certificate and export it with the matching private key as a password-protected PKCS#12 file. On Linux with OpenSSL 3, `-legacy` provides compatibility with macOS Keychain import. Enter a strong, nonempty export password when prompted and save it securely.

   ```bash
   openssl x509 -inform DER -in distribution.cer -out distribution.pem
   openssl pkcs12 -export -legacy -inkey distribution.key \
     -in distribution.pem -out distribution.p12
   base64 -w 0 distribution.p12 > distribution.p12.base64
   ```

4. Add these repository Actions secrets in GitHub's web UI:

   | Secret | Value |
   | --- | --- |
   | `APPLE_DISTRIBUTION_CERT_BASE64` | Contents of `distribution.p12.base64` |
   | `APPLE_DISTRIBUTION_CERT_PASSWORD` | The PKCS#12 export password |

How the upload job signs:

- It imports the `.p12` into a temporary keychain, and removes the keychain and the temporary credential files even on failure. A missing or invalid certificate never makes CI create a replacement.
- For each of the two App IDs it uses the App Store provisioning profile that contains this certificate, and creates the profile through the [App Store Connect API](https://developer.apple.com/documentation/appstoreconnectapi/post-v1-profiles) if there is none (with [`fastlane sigh`](https://docs.fastlane.tools/actions/sigh/), which the GitHub runner includes).
- It archives and exports with [manual signing](https://developer.apple.com/documentation/xcode/build-settings-reference) (`CODE_SIGN_STYLE = Manual`) and those profiles. Automatic signing archives with a development profile, which Apple cannot create for a team that has no registered device. An [App Store profile](https://developer.apple.com/help/account/provisioning-profiles/create-an-app-store-provisioning-profile/) contains only an App ID and a distribution certificate.

If Apple refuses to create a profile for lack of permission, create a new App Store Connect API key with the **Admin** role and replace the three `APP_STORE_CONNECT_API_*` secrets.

Keep the private key and `.p12` in secure backup, remove temporary copies when finished, and replace the two secrets before the certificate expires or is revoked. CI then creates new profiles for the new certificate.

### 5. Upload a Test Build From a Branch

To test an unmerged pull request on an iPhone, run the workflow on its branch:

```bash
gh workflow run voice-for-terminal-ios.yml --ref <branch> -f upload_to_testflight=true
```

In the web UI, choose the branch under **Run workflow** -> **Use workflow from**.

Every upload gets its own build number: the archive time in seconds since 1970 (UTC). Uploads run one at a time across all branches, so each number is higher than every earlier upload, also when you re-run an older run. The run's summary page shows the build number with its branch and commit, so you can find the build in TestFlight. The branch must contain this version of the workflow; merge `main` into an older branch first.

### 6. Upload From `main` and Install the Build

1. A TestFlight upload only runs when you start it by hand; pushes and merges to `main` build and test the app but never upload. Once all seven secrets are configured, open **Actions** -> **voice-for-terminal iOS** -> **Run workflow**, tick **Archive and upload a TestFlight build**, and run it on `main`. From a terminal, the same run is `gh workflow run voice-for-terminal-ios.yml --ref main -f upload_to_testflight=true`. To upload an unmerged pull request, see [Upload a Test Build From a Branch](#5-upload-a-test-build-from-a-branch).
   - If the box is left unticked or the secrets are not set yet, the `Build & Unit Tests` job still runs on every PR and push while the `Archive & Upload to TestFlight` job skips cleanly.
2. Wait for the `Archive & Upload to TestFlight` job to finish, then open **App Store Connect** -> **Apps** -> **/voice for terminal** -> **TestFlight**.
3. Wait a few minutes for Apple's build processing to complete, add yourself to an Internal Testing group, and install **TestFlight** from the iOS App Store on your iPhone.
4. Install **/voice for terminal** from TestFlight.

## First-Time App & Lock Screen Configuration

1. Open **/voice for terminal** once on your iPhone:
   - While no Receiver is paired, the app opens a two-step setup flow at launch: step 1 shows the one-line install command for macOS, Windows or Linux with **Copy Command** and **Share Command**, step 2 lets you choose **Same Wi-Fi** (default, nothing extra to install) or **Anywhere (needs Tailscale)** (with a macOS, Windows or Linux choice, the same one as on step 1, above a numbered Tailscale walkthrough, including **Copy Command** and **Share Command** on the Windows `tailscale serve` command) and scans the Pairing QR code. **Skip** goes straight to Settings and the Offline Mic Test. The same choices and steps are under **Setup & Help** -> **Setup Guide**.
   - Connect your iPhone to the same Wi-Fi as your laptop. The installer shows the [pairing QR code](#pairing-qr-code) when it finishes. To show it again, type `voice-qr` on your laptop.
   - Tap **Scan Pairing Code**, allow camera access, and point the camera at the code. Check the server host, then tap **Save & Test**, allow **Local Network** access when iOS asks, and verify it reports `Connected over Wi-Fi (/health ok)`. The test waits up to 20 seconds for your answer (8 seconds if Tailscale is paired too, then it tries Tailscale). If it fails, tap **Test Again**.
   - If you cannot scan and use **Anywhere (needs Tailscale)**, enter your Tailscale URL (`https://<laptop>.<tailnet>.ts.net`) and bearer token manually, tap **Save Token**, then tap **Test Connection**. The token is saved in Keychain with `kSecAttrAccessibleAfterFirstUnlock`.
   - Choose **Language** under **Dictation**: leave **Auto** (default) for mixed Turkish and English using the laptop's default setting, or choose **Turkish** / **English** for faster single-language dictation.
   - Changing only the URL keeps **Same Wi-Fi**. **Save Token** and **Undo Change** appear after you change the token. Saving a different token by hand removes the previous Receiver's Wi-Fi address. Scan the pairing code to restore **Same Wi-Fi**.
   - Tap **Allow** next to **Microphone**. If you previously denied access, tap **Open Settings**, then enable **Microphone**.
   - Confirm **Live Activities** shows `Enabled` (if not, enable it in iOS **Settings** -> **Apps** -> **/voice** -> **Live Activities**).
2. Ensure iOS allows Lock Screen access in **Settings** -> **Face ID & Passcode** -> **Allow Access When Locked**:
   - **Control Center:** ON
   - **Lock Screen Widgets:** ON
   - **Live Activities:** ON
3. **Add to the Lock Screen:**
   - Touch and hold the Lock Screen -> **Customize** -> **Lock Screen**.
   - Tap `-` on one of the two bottom corner controls (flashlight or camera), tap `+`, search for **/voice for terminal**, and add **Dictate**.
   - Tap **Done**.
4. **Assign to the Action Button (iPhone 15 Pro and newer):**
   - Open iOS **Settings** -> **Action Button** -> swipe to **Controls** -> tap **Choose a Control** -> search for **/voice for terminal** -> select **Dictate**.
5. *(Optional)* **Add the round widget:** Customize the Lock Screen as in step 3, tap the row under the clock, choose **/voice for terminal** and add **Dictate**. A tap needs Face ID or the passcode first. If iOS opens the app instead, it records there at once.
6. *(Optional)* Add **Dictate** to Control Center via the `+` button in Control Center. **Start Dictation** is also registered automatically as an App Shortcut for Siri, Spotlight, and the Action Button picker right after install, and tapping a laptop `ntfy` notification (its `ntfy_click_url` defaults to `"voice-for-terminal://dictate"`) opens /voice for terminal straight into recording. The one-time iOS placement steps are available inside the app under **Setup Guide**, alongside links to the [Privacy Policy](../docs/privacy.md) and [Support](../docs/support.md).

## Local Development (macOS)

```bash
cp ios/Config/Local.xcconfig.example ios/Config/Local.xcconfig
# Edit ios/Config/Local.xcconfig with your Team ID and bundle ID
cd ios
xcodegen generate
open VoiceForTerminal.xcodeproj
```

## What CI Proves vs. Manual On-Device Checks

The GitHub Actions workflow ([.github/workflows/voice-for-terminal-ios.yml](../.github/workflows/voice-for-terminal-ios.yml)) runs on the `xcode-27` runner with Xcode 27 (from April 2027, App Store Connect only accepts uploads built with the iOS 27 SDK or later), generates the Xcode project with XcodeGen, compiles both the `VoiceForTerminal` app and `VoiceForTerminalWidget` extension, and runs `VoiceForTerminalTests` on an iOS 18+ Simulator:

- **Proven by `voice-for-terminal-release-build` on every run:** a signing-free Release build for `generic/platform=iOS` with the required embedded `PlugIns/VoiceForTerminalWidget.appex`, and the app built with an iOS 27 SDK and with iOS 18.0 as the oldest version. `ios/Scripts/check_app_store_build.py` then checks that app for what an App Store upload needs, such as the SDK and the privacy manifest. Nothing is packaged, uploaded or released.
- **Proven by CI unit tests:**
  - `SilenceDetectorTests`: energy threshold, 10 s default post-speech silence auto-stop, speech resetting the silence clock, the default 8 s no-speech timeout and 300 s (5-minute) maximum length, reset behavior.
  - `DictationClientTests`: `GET /health` unauthenticated request, `POST /dictate` `Authorization: Bearer` header, `Content-Type: audio/mp4`, optional `X-Voice-For-Terminal-Language` header (`tr` for Turkish, `en` for English, omitted for Auto), raw body, clip-length-scaled timeouts up to 600 s, 25 MB limit, empty body rejection, status code mapping (`200`, `400`, `401`, `503`, `5xx`), no automatic resend after a timeout or `503`, the file name sent as the Clip id on the first try and on a retry, file deletion on success (also when an older Receiver leaves out `pasted`), file retention on failure, on `"pasted": false` and on an empty Transcript.
  - `UploadProgressTests`: over real connections to a local test server, the message for a timeout, a lost connection and a cancelled upload after the whole Clip was sent, for a connection lost in the middle of the Clip, and for a Receiver that is not there; a redirect that is not followed.
  - `PinnedTransportTests`: over real TLS, the paired certificate is accepted, another one is rejected, and a missing answer is reported as such.
  - `ReceiverEndpointsTests`: the same-Wi-Fi receiver accepting only a `.local` name, a valid port and a full fingerprint, its persistence and clearing, ignoring a tampered stored fingerprint, Wi-Fi listed before Tailscale, and a Wi-Fi-only pairing counting as configured.
  - `ReceiverRoutingTests`: the same-Wi-Fi route used first with its transport pinned to the paired fingerprint, Tailscale used only when the laptop cannot be reached on the Wi-Fi or its certificate does not match, an answer (or a sent upload) from the local receiver never retried over Tailscale, clear errors naming the likely causes or a mismatched certificate, the health check reporting which path worked, and a short local health timeout only when there is a fallback.
  - `ReceiverCheckTests`: the example answer that the laptop tests use too, a new random value and no token in each `/health` request, the Clip sent only after the right answer on both routes, nothing sent without it to a Receiver that has answered before, and an older Receiver still getting the Clip.
  - `CertificatePinningTests`: the fingerprint is the lowercase SHA-256 of the DER certificate, a matching certificate is accepted, and a different certificate or a malformed expected fingerprint is rejected.
  - `DictationStartTests` (with the real `AudioRecorder` on a mocked session): a start refused once works on the second try, a start refused twice says what to do and leaves no session, file or Live Activity behind, a start minutes after a sent Dictation begins like the first, every part of the code of a failed start, and one tap on the round widget in every order: only the app opens, the button and the app one after the other or at once, the button refused while the app opens, and a tap during a Dictation.
  - `DictationCoordinatorTests`: language header propagation on initial recording uploads and retries of saved recordings (keeping the recorded language across picker changes, relaunches, and newer uploads; legacy clips without a language retry with no header); every Unsent Clip kept when a later upload fails or the app closes mid-upload, each retried or discarded on its own; a new recording listed as unsent only after its upload fails; the 1-hour expiry, including a clip found expired at launch, on a new dictation, on a retry, or after a failed retry; a Clip that was not pasted or had no words kept and not shown as sent, with no Transcript in the Live Activity's failure message; the reason given for a press that cannot start or comes during a send, for a recording cut off by a call, an audio reset or the 5-minute cap, and for each kind of failed send; a Clip kept until the paired Receiver gives the right answer again; the hint to send again removed with the last Unsent Clip; an outdated running Live Activity shown as `Interrupted`; the **Stop** button shown only during `Recording`, sending once for two taps and never starting a Dictation; **Open Settings** offered only for denied microphone access; recordings left by an earlier launch that are not on the list deleted at launch, but none deleted when the stored list cannot be read; `isIdleTimerDisabled` enabled during recording and restored to its previous value on manual stop, silence auto-stop, 5-minute cap, no-speech discard, errors, task cancellation, and audio interruptions; inactive and background scene transitions keeping active dictation running without deactivating the shared audio session.
  - `SettingsStoreTests`: base URL normalization (https only, plain http only for `localhost`, no user name, password, query or fragment), language choice default (`Auto`) and `UserDefaults` persistence, each Unsent Clip keeping its own language and save time across reloads, the 1-hour expiry, migration of the single clip saved by earlier versions, `isConfigured` gating, a different token entered by hand removing the paired Wi-Fi receiver, the right answer of a Receiver remembered until a token is saved again, the Unsent Clip list surviving an app-update data-container move, and a real Keychain save/load round trip that reads back `kSecAttrAccessibleAfterFirstUnlock`.
  - `OfflineMicTestControllerTests` (with mocked recorder and player): level metering and duration formatting, no recording when microphone permission is denied, silence and 5-minute auto-stop keeping the clip, the no-speech timeout discarding it, playback and discard, removal of the previous clip on a new recording and of clips left by an earlier launch, the screen kept awake only while recording, the message after a stop that deletes the recording, and the Live Activity flagging only the `Sent` transcript preview as privacy-sensitive.
  - `AppURLRoutingTests`: `voice-for-terminal://dictate` URL parsing and `Info.plist` scheme registration, `AppShortcutsProvider` registration, starting a single recording on `voice-for-terminal://dictate`, ignoring duplicate opens while recording or starting, safe error messages for unknown paths (including `voice-for-terminal://pair` links, which change no settings), missing server configuration, or denied microphone permission, and silence auto-stop uploading with Live Activity updates and failure retention.
  - `PairingRequestTests`: pairing QR payload parsing (valid `v: 1` and `v: 2` payloads, including every example in `docs/pairing-payload-examples.json`, which the laptop tests use too, unknown versions, malformed `host`, `port`, `fp` or `ts`, missing or empty fields, plain HTTP rejection for non-localhost hosts, disguised hosts, unknown extra keys ignored, non-JSON text rejected), host-only confirmation display, token redaction, and the coordinator's pairing gate (staging a scanned code or cancelling the confirmation writes no settings; applying the confirmed request after the alert closes saves the URL and token, and the Receiver has to answer anew).
  - `SetupFlowTests`: the install command for each computer system, the setup flow opening at launch only while no Receiver is paired, dismissing it for the rest of that launch, the connection-mode defaults, step presentation and Windows `tailscale serve` command for **Same Wi-Fi** and **Anywhere (needs Tailscale)** across macOS, Windows and Linux, one computer choice shared by the install command and the Tailscale steps, and only a successful health check allowing **Done**.
- **Proven by the `voice-for-terminal-simulator-demo` job** (pull requests, manual **Run workflow** and pushes to `main`): it starts `voice-for-terminal-server` on the runner (CPU `tiny.en`, `--no-paste`, `http://localhost:8765`), and `DictationDemoUITests` drives a Debug build that sends the bundled `sample-dictation.m4a` clip instead of the microphone and shows the returned transcript. `SetupFlowUITests` starts the app unpaired and checks the install step for all three systems, both connection choices (**Same Wi-Fi** and **Anywhere (needs Tailscale)** with its computer choice and Tailscale walkthrough, including **Copy Command** and **Share Command** on the Windows `tailscale serve` command) on the Pairing step and in the Setup Guide, the computer choice above the Tailscale steps at the largest text size, the order of the Triggers in the Setup Guide, and **Skip** to Settings; it does not scan a code or complete a Pairing. `LiveActivityUITests` taps twice at the edge of the Live Activity, checks that the app does not open and that the sample Clip is sent, and saves pictures of the Live Activity; it is skipped when the Simulator does not show one. The job records the Simulator with `xcrun simctl io recordVideo`, uploads the video as the `voice-for-terminal-simulator-demo-video` artifact and the setup screenshots as `voice-for-terminal-ui-test-screenshots`; the separate `voice-for-terminal-release-build` job checks the Release build without the Debug-only sample-clip code on PRs too.

### App Store and README Pictures

The `voice-for-terminal-app-store-screenshots` job makes one set of pictures for the App Store page and the README. It runs only when started by hand, and then without the other jobs of the workflow:

```bash
gh workflow run voice-for-terminal-ios.yml --ref <branch> -f app_store_screenshots=true
```

`AppStoreScreenshotTests` drives a Debug build with made-up data and no Receiver, on one Simulator for each [display size Apple asks for](https://developer.apple.com/help/app-store-connect/reference/app-information/screenshot-specifications). `ios/Scripts/app_store_screenshots.py` makes the pictures from these screens. It fails if a screen is missing or has a size Apple does not accept, or if a README picture is larger than 300 KB, but still finishes the other pictures. The `voice-for-terminal-app-store-pictures` artifact holds:

- `store-large-...` and `store-medium-...`: the App Store pictures, with one line of text above each. The script draws what the Simulator cannot show: the computer with the Pairing QR code and with the Transcript, and the round widget on the Lock Screen, because no documented test call adds one. That picture shows the upper part of the Lock Screen larger, and in dark appearance.
- `store-real-large-...` and `store-real-medium-...`: another App Store set, made only from real screens of the app.
- `github-...`: small pictures without the line of text, to be copied to `docs/images/`, and `github-pictures.md` with their captions and alt texts for the README.

The plain screens are in the `voice-for-terminal-app-store-screens` artifact.

Run it again after a change to a screen it shows.

**The iOS Simulator cannot prove lock-screen behavior.** After installing your first TestFlight build on a real iPhone, run these manual checks:

1. **Settings & health check:** With the iPhone on the same Wi-Fi as the laptop, scan the `voice-qr` QR code and tap **Save & Test**. Confirm iOS shows the **Local Network** prompt (allow it), the app shows `Connected over Wi-Fi (/health ok)`, and grant Microphone permission.
   - **Pinning:** Pair, then run `voice-qr` on a second laptop that has its own certificate (or delete `~/.config/voice-for-terminal/tls/` and restart the service so a new certificate is made) and confirm the app now reports that the device on this Wi-Fi is not the laptop you paired, instead of connecting.
   - **IP change:** Disconnect and reconnect the laptop (or restart the router) so it gets another IP address, then dictate again without re-pairing, including from the Lock Screen control and the Action Button.
   - **Blocked network:** On a guest or client-isolated Wi-Fi, confirm the app names the likely causes (same Wi-Fi, a network that blocks devices, laptop asleep) instead of a raw network error.
   - **Local Network denied:** Turn off Local Network for the app in iOS Settings and confirm the same clear error appears.
   - **Firewall:** On an Omarchy laptop with `ufw` active, confirm the installer asked before using `sudo` and that dictation works afterwards.
   - **Anywhere (needs Tailscale):** With Tailscale set up on both devices, pair again, leave the Wi-Fi (use cellular), and confirm `Connected over Tailscale`.
   - **Paired Receiver check:** Then stop the Receiver, dictate over Tailscale, and confirm `This is not your paired Receiver. Nothing was sent.` and an Unsent Clip. Start the Receiver again and confirm that **Send Again** sends it.
2. **Locked Action Button / Lock Screen control start:** Lock the iPhone (Face ID away from face), press the Action Button or Lock Screen **Dictate** control, and confirm the orange mic dot and `Recording` Live Activity with ticking timer appear without unlocking or opening the app. Repeat with the app closed and with it in the background, also some minutes after the last Dictation, with no other app using audio. Repeat while music plays on Bluetooth headphones: the music stays on them, and the Clip comes from the iPhone microphone. Repeat with wired headphones and compare the Clip with one from an in-app start. After a failed start, open the app, read the error and code with VoiceOver, and confirm an in-app start works and the code clears. Session-policy unit tests cannot establish that iOS permits the background start on a real iPhone.
3. **Auto-stop on silence & upload:** Speak a mixed Turkish + English prompt, pause for ~10 seconds, and confirm recording stops automatically, Live Activity transitions `Sending` -> `Sent` with transcript preview, text pastes into your laptop window, and the Live Activity auto-dismisses.
4. **Manual second-press stop:** Start recording while locked, speak, and press the Action Button / Lock Screen control a second time mid-sentence to verify immediate stop and upload. Note whether iOS asks for Face ID. Repeat with a tap anywhere on the Live Activity on the Lock Screen, also at its edge and with two quick taps, and with **Stop** in the expanded Dynamic Island. Check that the app does not open and that the text is pasted once.
5. **Round widget:** Add **Dictate** under the clock and close the app. Tap the widget, authenticate, and confirm that `Recording` starts without opening the app, or that the app opens and records at once. Repeat with a tap at the edge of the circle, with the iPhone already unlocked, and with the app closed. Tap the widget during a recording and confirm that it stops and sends, and that no second Dictation starts.
6. **Failure retention & retry:** Stop the laptop receiver temporarily, dictate while locked, check the Live Activity alert and retry instructions, restart the laptop receiver, open /voice for terminal Settings, and verify **Send Again** sends the saved recording.
7. **Bad token error:** With Tailscale configured, change the token and tap **Save Token**. Confirm **Same Wi-Fi** disappears and the app explains how to restore it. Dictate, check for `Unauthorized (401)` in **Last Dictation**, then scan the pairing code again.
8. **Screen-awake & mid-recording lock check:** Set iOS Auto-Lock to 30 seconds, start an in-app dictation, speak continuously past 30 seconds without touching the screen, and confirm the screen stays awake and recording continues. Next, start an in-app dictation, press the side button to lock the iPhone mid-sentence, keep speaking, pause for ~10 seconds (or press the Lock Screen control), and confirm the Live Activity updates `Sending` -> `Sent` and the full transcript pastes on the laptop. Finally, confirm Auto-Lock turns the screen off normally again after recording finishes.
9. **No late paste, no second paste:** Make the Receiver slow (`device = "cpu"` with a large `model`), dictate a long Clip and keep the iPhone locked. Confirm that **Last Dictation** shows `No answer in time` after about 30 seconds and that nothing is pasted later. Then click into another window, open the app and tap **Send Again**, and confirm that the text is pasted there once.
