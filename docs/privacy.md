# /voice for terminal Privacy Policy

/voice for terminal does not collect, track, sell, or share personal data, analytics, telemetry, or crash reports. There are no developer-operated servers.

If you install a test version through Apple's TestFlight, Apple itself collects crash logs, usage information and any feedback you submit, and shares them with the developer. This comes from TestFlight, not from the app, and never includes your audio or transcripts unless you put them in your feedback. See Apple's [TestFlight page](https://testflight.apple.com/).

## Audio Recordings

- **Offline Mic Test:** Recordings made with the in-app Offline Mic Test stay strictly on your iPhone in temporary app storage and are deleted when discarded, when replaced by a new test clip, or, if iOS closes /voice for terminal while a clip is kept, the next time you open /voice for terminal. Nothing leaves your device.
- **Dictation to Your Receiver:** When you scan or enter your own Receiver URL and bearer token, /voice for terminal sends your `.m4a` Clip directly over HTTPS to the Receiver you configured (your own computer, on the **Same Wi-Fi** or, if you set it up, from **Anywhere (needs Tailscale)**). The app does not send your Clips or Transcripts to the developer; TestFlight feedback is described above. Before each upload, the app sends the Receiver a new random value, without your token, and the Receiver answers with a code that needs your token. Once your Receiver has given the right answer, the app sends neither the token nor a Clip without it, until you pair again.
- **Temporary Retention on Failure:** Successful uploads delete the local `.m4a` recording immediately. If an upload fails, or your computer could not paste the text or heard no words, the recording stays in local app storage as an unsent recording. Every unsent recording is kept for up to 1 hour, across a restart of /voice for terminal, and then deleted the next time /voice for terminal runs; you can tap **Send Again** or **Discard Clip** on any of them before that. The app marks unsent recordings to be left out of iCloud and computer backups of your iPhone.

## Local Data Stored on Your Device

- **Receiver Address, Receiver Check, Language Choice, and Unsent Recording Details:** Stored locally on your iPhone in `UserDefaults`. The receiver address is your laptop's local name and port, its certificate fingerprint, and the optional Tailscale URL. The Receiver check is one yes or no: whether the Receiver you paired has shown that it is the paired one. Unsent recording details are, for each recording not sent yet, including one being uploaded, its file name, the language chosen when it was recorded, when it was saved, and why it was not sent, never the Transcript.
- **Bearer Token:** Stored locally in the iOS Keychain (`kSecAttrAccessibleAfterFirstUnlock`) so Lock Screen dictation can authenticate while the device is locked.

## Deleting Your Data on Your iPhone

- **Unsent Clips:** tap **Discard Clip** on each one under **Unsent Clips**. A Clip that is being sent can be discarded only after that.
- **Offline Mic Test:** tap **Discard Test Clip**.
- **Pairing:** under **Receiver**, delete the text in **Bearer token** and tap **Save Token**. This removes the bearer token from the Keychain, and the **Same Wi-Fi** address. Then delete the text in **Tailscale URL (optional)**, if there is any.
- **Settings:** set **Language** to **Auto** to remove the stored choice.
- **Everything at once:** first remove the Pairing as above, then delete the app. Deleting the app deletes its settings and recordings. If you skip the first step, iOS can keep the bearer token in the Keychain, where the app finds it if you install it again.

A backup of your iPhone made before can still hold the settings and the bearer token, and restoring it can bring them back.

Removing data from your iPhone changes nothing on your computer. To delete what is there, see [What Uninstalling Keeps](#what-uninstalling-keeps).

## Data Stored on Your Computer

The Receiver runs on your own computer: Windows, macOS or Linux. It makes the Transcript there, with no cloud speech service. It decodes each Clip in memory and never saves Clips to disk.

It keeps the last Transcripts, at most 1,000 completed Clips, in memory for about an hour after their last request finishes, so that **Send Again** does not paste the same text twice. A Transcript stays in memory while any request is still using it. The Receiver never writes them to disk, and they are gone when it stops or restarts. On Linux, `wl-copy`, which puts the Transcript on the clipboard, uses a temporary file for it in `/tmp` that only your account can read, and deletes that file at once, or in old versions such as 2.0.0 when something else is copied. While the computer sleeps, the hour may stand still. It keeps no other history of Transcripts.

| What | Windows | macOS | Linux |
| --- | --- | --- | --- |
| Pairing settings: config, bearer token, certificate; also your global word list | `%USERPROFILE%\.config\voice-for-terminal` | `~/.config/voice-for-terminal` | `~/.config/voice-for-terminal` |
| The program | `%LOCALAPPDATA%\voice-for-terminal\app` | `~/.local/share/voice-for-terminal` | `~/.local/share/voice-for-terminal` |
| The `voice-qr` command | in the program folder | `~/.local/bin/voice-qr` | `~/.local/bin/voice-qr` |
| Speech models | `%LOCALAPPDATA%\voice-for-terminal\cache` | `~/Library/Caches/voice-for-terminal` | the shared Hugging Face cache, normally `~/.cache/huggingface`, or your own `HF_HOME` folder |
| Log | `%LOCALAPPDATA%\voice-for-terminal\logs` | `~/Library/Logs/voice-for-terminal` | the systemd user journal |

- **PATH:** only after you agree, the installer adds the folder of `voice-qr` to your PATH: one marked line in your shell's start file on Linux and macOS (for Bash in two files), one entry for your account on Windows.
- **Clipboard:** each Transcript replaces what was on your computer's clipboard and stays there until you copy something else. If you use a clipboard history or clipboard sync, that program can keep or send it.
- **Log:** the log holds times, the method, status and start of the path of each request, the length and detected language of a Clip, the number of characters, the local address of a device whose connection failed, and the paths of project word lists it used. It never holds a Clip or the Receiver's bearer token. It does not hold the Transcript, with one exception: when you say a snippet's trigger phrase, the log names that phrase. When a paste fails, the log names the tool and the reason, never the text. On Windows and macOS the log is one file and one older part, `receiver.log.1`, of about 5 MB each at most; on Linux the journal has its own limit.
- **Window title:** to find your project's word list, the Receiver reads the title of the focused window, the names of running programs and, on Hyprland, the folders of the programs in that window. This stays on your computer.

### What Leaves Your Computer

- **The Transcript**, or the snippet text pasted in its place, goes back to your iPhone, over the same encrypted connection the Clip came in on.
- **On your local network**, the Receiver announces a generated name, its address, its port and its certificate fingerprint, so your iPhone can find it.
- **Downloads:** the installer gets the program and its packages from GitHub, PyPI and Astral (`uv`). The speech model comes from Hugging Face, which the Receiver may also contact when it loads the model. These services see your internet address, never a Clip or a Transcript.
- **Optional `ntfy` notification:** a fixed title and "Speak now" text, the tap link and, if you set one, your `ntfy_token` go to the `ntfy` server you chose.
- **Anywhere (needs Tailscale), optional:** Clips and Transcripts travel encrypted through your own Tailscale network.

### What Uninstalling Keeps

- **Plain uninstall** (`install.sh --uninstall`, `install.ps1 -Uninstall`): removes the program, its autostart, the `voice-qr` command with its PATH entry and the Receiver's own Tailscale route. Your Pairing settings and word list stay, so installing again needs no new Pairing. The logs and speech models stay too, on Windows the firewall rules, and on Linux the Start-Dictation keybind if the installer added one.
- **Full removal** (`install.sh --uninstall --purge`, `install.ps1 -Uninstall -Purge`): also removes the Pairing settings and the global word list. On Linux and macOS, nothing behind a link is deleted: if the settings folder or a file in it is a link, the installer names what was kept. On Windows and macOS it also removes the Receiver's logs and its own speech models, and on Windows its firewall rules. On Linux it also removes the Start-Dictation keybind if the installer added one.
- **Always left for you:** on Linux, the speech model in the shared Hugging Face cache, a Python that `uv` downloaded, the journal and any `ufw` rule; on macOS, the Accessibility and Firewall entries in System Settings; on Windows, a model folder you chose yourself with `HF_HOME`; Tailscale routes that do not belong to the Receiver, and the Receiver's own route if the uninstall could not check or remove it (it then says so); and word lists inside your own projects.

## Permissions

On your iPhone:

- **Microphone:** Used only when you actively start dictation or run the Offline Mic Test.
- **Camera:** Used only to read the pairing QR code shown on your laptop after you tap **Scan Pairing Code**. /voice for terminal does not save or upload camera images.
- **Local Network:** Used only to connect to your own laptop on your Wi-Fi. iOS asks the first time the app connects. /voice for terminal does not scan or contact any other device.
- **Live Activities:** Used to display recording and upload status on the Lock Screen and Dynamic Island. A failed send can trigger a Live Activity alert with sound and retry instructions. The alert contains no Transcript. After a successful uninterrupted Dictation, the Live Activity briefly shows a transcript preview. /voice for terminal marks that preview as privacy-sensitive for iOS to redact, but does not guarantee that iOS hides it while your device is locked.

To take back a permission, open iOS **Settings -> Apps -> /voice** and switch it off. iOS Settings shows /voice for terminal as **/voice**. **Microphone**, **Camera** and **Local Network** are also under **Settings -> Privacy & Security**.

- **Without Microphone:** you cannot start a Dictation or the Offline Mic Test.
- **Without Camera:** **Scan Pairing Code** does not work, so you cannot set up **Same Wi-Fi** anew. A Pairing you already have keeps working, and you can still enter a Tailscale URL and bearer token by hand.
- **Without Local Network:** the app cannot reach your Receiver over **Same Wi-Fi**. **Anywhere (needs Tailscale)** still works if you set it up.
- **Without Live Activities:** you cannot start a Dictation, not even inside the app. The Offline Mic Test still works.

On your computer:

- **macOS, Accessibility:** needed to press `Cmd+V` for you and to read the focused window's title. macOS calls the Receiver `python3` or `python3.12`. This is /voice for terminal: a private copy that only it uses. Switch it on once.
- **macOS, incoming connections:** needed so your iPhone can reach the Receiver. macOS names `python3` or `python3.12` here too.
- **Windows, one administrator approval (optional):** adds two firewall rules for the Receiver's own program, only on Private networks and only for devices on your local network. The Receiver itself runs without administrator rights.
- **Linux, `sudo` (optional):** only after you agree, to open the Wi-Fi port in `ufw` for private address ranges.
- **macOS 15 and newer, Local Network:** needed so the Receiver can announce itself and your iPhone can find it. macOS asks once and names `python3` or `python3.12`.
- **Linux and macOS, `sudo` for Tailscale (optional):** if Tailscale is signed in but needs operator permission to serve the Receiver, the installer asks first, and Enter means no. Only after a yes does it run `sudo tailscale set --operator` for your account; `sudo` may ask for your password. Your account may from then on manage Tailscale on this computer without `sudo`. Uninstalling does not change this; to take it back, run `sudo tailscale set --operator=""`.

## Third-Party Services & Tracking

/voice for terminal includes no advertising frameworks, analytics SDKs, or third-party tracking. Its iOS privacy manifest (`ios/VoiceForTerminal/PrivacyInfo.xcprivacy`) declares `NSPrivacyTracking = false` and no collected data types.

## Questions

For help or privacy questions, see [Support](support.md) or open an issue at [github.com/s10ege/voice-for-terminal/issues](https://github.com/s10ege/voice-for-terminal/issues). You can also write to [voiceforterminal@icloud.com](mailto:voiceforterminal@icloud.com).
