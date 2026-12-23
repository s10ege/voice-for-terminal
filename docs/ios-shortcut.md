# /voice for terminal iOS Shortcut (Instant Free Client)

Use Apple's built-in **Shortcuts** app as a /voice for terminal iPhone client with no Apple Developer account, Xcode, TestFlight, or sideloading required. It works on any iPhone (including models without an Action Button) and talks directly to the same `POST /dictate` endpoint on your laptop over Tailscale HTTPS. The Shortcut cannot pin the laptop's Wi-Fi certificate, so it needs the optional Tailscale route; for the same-Wi-Fi default, use the app.

## Quick Install (iCloud Share Link)

> **[PLACEHOLDER - iCloud Shortcut share link coming soon]**
>
> _The maintainer will publish a ready-to-import `icloud.com/shortcuts/...` link here, configured with Shortcuts **Import Questions** for your server URL and bearer token (with no hardcoded values). Until that link is added, build the Shortcut by hand in about two minutes using the steps below._

## Prerequisites

- Your laptop receiver (`voice-for-terminal-server`) is running and exposed over Tailscale HTTPS (`tailscale serve --bg http://127.0.0.1:8765`). Check the base URL with `tailscale serve status` (format: `https://<laptop>.<tailnet>.ts.net`).
- **Tailscale** is installed and connected to the same tailnet on your iPhone.
- You have your bearer `token` from `~/.config/voice-for-terminal/config.toml` on the laptop.

## Build the Shortcut by Hand

Open the **Shortcuts** app on your iPhone, tap **+** to create a new shortcut, and name it **`/voice for terminal`**.

Add these five actions in order:

1. **Text** (server URL)
   - Add the **Text** action.
   - Enter your laptop's Tailscale HTTPS base URL with **no trailing slash**, for example:
     `https://<laptop>.<tailnet>.ts.net`

2. **Text** (bearer token)
   - Add a second **Text** action.
   - Paste your `token` from `~/.config/voice-for-terminal/config.toml`.
   - *Tip: you will pick these two `Text` actions as variables in step 4; pay attention to which `Text` bubble is the URL and which is the token.*
   - *Warning: do not share your configured Shortcut, because it contains your tailnet hostname and token. Clear both `Text` actions before sharing it.*

3. **Record Audio**
   - Add the **Record Audio** action.
   - Tap the `>` disclosure arrow and set:
     - **Audio Quality:** `Normal` (records `.m4a` AAC, compact and fast to upload)
     - **Start Recording:** `Immediately`
     - **Finish Recording:** `On Tap`

4. **Get Contents of URL**
   - Add the **Get Contents of URL** action.
   - **URL:** Tap the URL field, use **Select Variable** to insert the **first `Text` action** (server URL), and type `/dictate` immediately after it with no space:
     `<Server URL>/dictate`
   - Tap the `>` disclosure arrow to expand the request options:
     - **Method:** `POST`
     - **Headers:** Tap **Add new header**
       - **Key:** `Authorization`
       - **Text:** Type `Bearer ` (including the single space after `Bearer`), then use **Select Variable** to insert the **second `Text` action** (bearer token) so the value is `Bearer <Token>`.
     - **Request Body:** Change from `JSON` to **`File`**.
     - **File:** Tap **Choose Variable** -> **Select Variable** and select **`Recorded Audio`** (the output of step 3).

5. **Show Result**
   - Add the **Show Result** action.
   - Set its input to **`Contents of URL`** (Shortcuts links this to step 4 automatically; if not, select `Contents of URL` manually).

### First-Run Test and Permissions

1. Run **/voice for terminal** once from the Shortcuts app.
2. When iOS prompts for **Microphone** access and permission to connect to `https://<laptop>.<tailnet>.ts.net`, tap **Allow** / **Always Allow**.
3. Speak a sentence, then tap the screen to finish recording.
4. Your laptop transcribes the audio locally and pastes the text into the focused window without pressing Enter. The iPhone shows the server's reply, for example `{"text": "your sentence", "pasted": true}`. `"pasted": false` means that the text could not be pasted; see [Support](support.md#the-transcript-arrives-but-nothing-is-pasted).
5. Keep the Shortcut open until the reply appears. If it stops waiting before that, the laptop does not paste, and the text is lost, because the Shortcut keeps no recording. The app keeps it and can send it again.

## Ways to Start the Shortcut

### 1. Back Tap (Any iPhone, No Action Button Needed)

1. Open iOS **Settings** -> **Accessibility** -> **Touch** -> **Back Tap**.
2. Choose **Double Tap** or **Triple Tap**.
3. Scroll to **Shortcuts** and select **/voice for terminal**.

### 2. Lock Screen or Control Center

- **Control Center:** Swipe down from the top-right corner -> tap **+** -> **Add a Control** -> search **Shortcuts** -> pick **Run Shortcut** -> tap it and choose **/voice for terminal**.
- **Lock Screen:** Touch and hold the Lock Screen -> **Customize** -> **Lock Screen** -> tap a bottom-corner control slot (iOS 18+) or the widget row -> add **Shortcuts** -> choose **/voice for terminal**.
- **Action Button (iPhone 15 Pro and newer):** Open **Settings** -> **Action Button** -> swipe to **Shortcut** -> select **/voice for terminal**.

### 3. After the Laptop's `ntfy` Notification

If you use `voice-for-terminal-notify` from a laptop keybind to cue your phone, tapping the notification opens the /voice for terminal iOS app, not the Shortcut. When the notification chimes, start the Shortcut from one of the triggers above instead. Without the app installed, set `ntfy_click_url = ""` in `~/.config/voice-for-terminal/config.toml` so the notification is a cue only.

## Shortcut vs. Native iOS App

| Capability | iOS Shortcut | Native iOS App ([`ios/`](../ios/)) |
| --- | --- | --- |
| Setup | Built-in Shortcuts app, free, ~2 minutes | Requires Apple Developer / TestFlight or sideloading |
| Works without Action Button | Yes (Back Tap, Lock Screen, Control Center) | Yes (Lock Screen & Control Center controls, `ntfy` tap via `voice-for-terminal://dictate`) |
| Recording while locked | Prompts to unlock | Zero-unlock via `AudioRecordingIntent` |
| Long dictations (Auto-Lock) | Stops when Auto-Lock turns the screen off | Keeps the screen awake and continues if locked |
| Auto-stop on silence | No (tap to finish recording) | Yes (~10 s trailing silence auto-stop, 5-minute cap) |
| Live Activity & retry queue | No | Yes |

## Troubleshooting

**Show Result** displays the server's JSON reply, so match what you see:

- **`{"error": "unauthorized"}`:** Verify the `Authorization` header value starts with `Bearer ` (one space) followed by the exact `token` from `~/.config/voice-for-terminal/config.toml`.
- **`{"error": "not found"}`:** Check that **Method** is `POST` and that the URL ends in exactly `/dictate`, all lowercase, with no typo and no `/` after it (`/dictate/` fails).
- **`{"error": "undecodable audio"}`, `{"error": "empty body"}`, or another `Content-Length` error:** Confirm **Request Body** in **Get Contents of URL** is set to **File** and points to **Recorded Audio** (not `JSON` or `Form`).
- **`{"error": "audio is longer than 30 minutes"}`:** Record again and tap to finish before 30 minutes, or split a long dictation into several.
- **`{"error": "transcription failed"}`:** The laptop could not transcribe the recording; check the receiver log with `journalctl --user -u voice-for-terminal.service` on Linux, `tail -n 50 ~/Library/Logs/voice-for-terminal/receiver.log` on macOS or `Get-Content -Tail 50 $env:LOCALAPPDATA\voice-for-terminal\logs\receiver.log` in PowerShell on Windows.
- **Connection fails or times out:** Confirm Tailscale is connected on the iPhone and `tailscale serve status` on the laptop shows your HTTPS URL forwarding to `http://127.0.0.1:8765`.
- **Recording stops when the screen turns off:** The Shortcut's **Record Audio** action ends when iOS Auto-Lock turns the screen off. For long dictations, raise Auto-Lock (**Settings** -> **Display & Brightness** -> **Auto-Lock**) or use the native /voice for terminal iOS app.

## Note for Maintainers Publishing the iCloud Link

Before generating the public iCloud share link in the Shortcuts app:

1. Clear both **Text** actions so no Tailscale hostname or bearer token is stored in the shared Shortcut.
2. Open Shortcut Details (`i`) -> **Setup** -> **Add New Question** and add two **Import Questions**:
   - Action 1 (**Text**): prompt for the /voice for terminal server URL (`https://<laptop>.<tailnet>.ts.net`, no trailing slash), empty default.
   - Action 2 (**Text**): prompt for the bearer token from `~/.config/voice-for-terminal/config.toml`, empty default.
3. Share -> **Copy iCloud Link** and replace the placeholder at the top of this file.
