# /voice for terminal

Dictate wherever you type

Dictate from a locked iPhone, using local Whisper. The words land where your cursor is, in a terminal, browser, chat, e-mail or document. On GNOME and KDE Plasma you [paste them by hand](#pasting-on-linux), and also in a Windows window that runs as administrator. Your iPhone connects over the **Same Wi-Fi** (default, nothing extra to install) or from **Anywhere (needs Tailscale)**.

<table><tr>
<td align="center" width="20%"><a href="docs/images/github-1-main-screen.png"><img src="docs/images/github-1-main-screen.png" alt="Main screen of the iPhone app with a paired Receiver and the Start Dictation button" width="160"></a><br>Main screen</td>
<td align="center" width="20%"><a href="docs/images/github-2-pairing.png"><img src="docs/images/github-2-pairing.png" alt="A computer shows the Pairing QR code, and the iPhone app asks whether to pair with that Receiver" width="160"></a><br>Pairing</td>
<td align="center" width="20%"><a href="docs/images/github-3-lock-screen-widget.png"><img src="docs/images/github-3-lock-screen-widget.png" alt="iPhone Lock Screen with the round Dictate widget, a microphone, below the clock" width="160"></a><br>Round widget</td>
<td align="center" width="20%"><a href="docs/images/github-4-lock-screen-recording.png"><img src="docs/images/github-4-lock-screen-recording.png" alt="iPhone Lock Screen during a Dictation: Recording, the running time and a Stop button" width="160"></a><br>Recording</td>
<td align="center" width="20%"><a href="docs/images/github-5-computer.png"><img src="docs/images/github-5-computer.png" alt="Drawing of a mail, a document and a terminal window, each with a Transcript at the cursor" width="160"></a><br>On your computer</td>
</tr></table>

_Made-up data. The iPhone screens are from the iOS Simulator; the computer windows and the round widget are drawn._

**Supported systems:** Windows 10/11, macOS 13+, and Wayland Linux. See [Supported Systems](#supported-systems) to install.

Press the iPhone **Action Button** (or a Lock Screen control) without unlocking or opening an app (or tap the round Lock Screen widget, which needs Face ID or the passcode; if iOS does not allow that start, start in the app), speak in Turkish, English, or mixed Turkish + English, pause for ~10 seconds (or press again, or tap **Stop** in the Live Activity, to send immediately), and watch the Transcript paste as clean UTF-8 text where your cursor is, without pressing Enter.

**Get the iPhone app:** [join the test on TestFlight](https://testflight.apple.com/join/PXwx12KZ) now, for early testing. The App Store comes next, for the public launch. See [iPhone Setup](#iphone-setup).

A Dictation started in the app keeps the screen awake while you speak and restores the previous Auto-Lock behavior when it ends. If you lock the iPhone or switch apps mid-Dictation, it continues in the background.

The capitalized words Dictation, Clip, Transcript, Receiver, Pairing and Trigger are defined in [`GLOSSARY.md`](GLOSSARY.md).

![/voice for terminal iOS Simulator dictation demo](docs/simulator-demo.gif)

_iOS Simulator recording of a Debug build: a UI test sends a bundled sample Clip to the localhost `voice-for-terminal-server` Receiver and shows the returned Transcript (GitHub Actions macOS runner, CPU `tiny.en`, `--no-paste`)._

---

## Supported Systems

One command installs the Receiver on your computer, starts it now and at every login, and shows the Pairing QR code. To pair, connect your iPhone to the same Wi-Fi as the computer, open /voice for terminal, tap **Next: Pair with Your Receiver**, then **Scan Pairing Code**, scan the code and tap **Save & Test**. When iOS asks to find devices on your local network, tap **Allow**. If you skipped the setup flow, **Scan Pairing Code** is on the app's main screen. See [iPhone Setup](#iphone-setup) for the app itself.

**To show the Pairing QR code again**, type `voice-qr` in a new terminal on your computer, on any of the three systems. Phones that are already paired keep working. When the command's folder is not on your PATH, the installer asks before it adds it: one marked line in your shell's start file on Linux and macOS (for Bash in two files), one entry for your account on Windows. After a no, or with no one to ask, it prints what to run instead. If the command is not found, run the install command again.

For your first Dictation, click into your terminal, tap **Start Dictation** in the app, speak, then pause for about 10 seconds. The Lock Screen control, the Action Button and the round Lock Screen widget need a one-time setup, described in the app's **Setup Guide**. If the installer stops with "Timed out" or "was not ready", the speech model is probably still downloading; see [Support](docs/support.md#the-installer-stops-with-timed-out-or-was-not-ready-after-300-seconds).

| Your computer | Install steps | Speech runs on | First download |
| --- | --- | --- | --- |
| Windows 10/11 (64-bit) with an NVIDIA GPU | [Windows](#receiver-setup-windows) | the graphics card, `large-v3-turbo` model | about 2.9 GB: 1.3 GB of CUDA libraries and a 1.6 GB model |
| Windows 10/11 (64-bit) without one | [Windows](#receiver-setup-windows) | the processor, `small` model | about 0.7 GB, most of it the model |
| Mac with Apple Silicon, macOS 14+ | [macOS](#receiver-setup-macos) | the Mac's GPU with MLX, `large-v3-turbo` model | a 1.6 GB model, plus Python packages |
| Intel Mac, or Apple Silicon with macOS 13 | [macOS](#receiver-setup-macos) | the processor, `small` model | a 0.5 GB model, plus Python packages |
| Linux (Wayland) with an NVIDIA GPU | [Linux](#receiver-setup-linux--wayland--hyprland) | the graphics card, `large-v3-turbo` model | about 1.3 GB of CUDA libraries and a 1.6 GB model, plus Python packages |
| Linux (Wayland) without one | [Linux](#receiver-setup-linux--wayland--hyprland) | the processor, `small` model | a 0.5 GB model, plus Python packages |

**/voice for terminal is a personal project.** Older and Intel Macs are tested only on the maintainer's own hardware, and speed there may vary. It has been tried by hand on a Windows computer and on an Intel Mac with macOS 13. Apple Silicon Macs (MLX engine) are verified on GitHub's Apple Silicon CI runners and have not been tested on a desk Mac.

The same on all three systems:

- **Pasting is automatic and fits your keyboard layout.** There is nothing to choose. On a Mac you first [allow it once](#pasting-on-macos); on Linux with GNOME or KDE Plasma [you paste by hand](#pasting-on-linux). Line breaks, tabs and other control characters become spaces, and the Receiver never presses Enter. The Transcript replaces what was on your clipboard and stays there, so you can paste it again by hand.
- **Start-Dictation shortcut (optional).** The installer offers up to five keyboard shortcuts, or **Skip**. The default is `Ctrl+Alt+V` on Windows (another letter if your keyboard layout needs that one), `Cmd+Ctrl+V` on macOS and `Super+Shift+V` on Linux. Pressing it sends a "speak now" notification to your iPhone; it cannot start the microphone. It does nothing until you [set up `ntfy`](#5-optional-laptop-nudge-trigger-ntfy-chime). On Linux it works through a keybind in your desktop's own settings: the installer offers to add it on Omarchy and Hyprland, and prints the command to bind on other desktops or when Hyprland uses `hyprland.lua`.
- **Changing the shortcut later.** Open `config.toml` in a text editor: run `notepad "$env:USERPROFILE\.config\voice-for-terminal\config.toml"` in PowerShell on Windows, or `open -e ~/.config/voice-for-terminal/config.toml` in Terminal on macOS. On Linux it is `~/.config/voice-for-terminal/config.toml`. Change the letter or the keys in `start_dictation_shortcut`, for example to `"ctrl+alt+b"` on Windows, `"cmd+ctrl+b"` on macOS or `"super+shift+j"` on Linux; `""` means none. Then restart the Receiver on [Windows](#receiver-commands-on-windows) and [macOS](#receiver-commands-on-macos), or run the install command again on Linux. To see the list of choices again, delete that line and run the install command again.

### Graphics Card or Processor

On Windows and Linux, `device = "auto"` in `config.toml` (the default) uses your NVIDIA GPU through CUDA if there is one, and the processor if not. The CUDA libraries come with the install; you only need the NVIDIA driver.

- **The GPU runs out of memory:** the Receiver switches to the processor, tries that Clip again once, and stays on the processor until it restarts. It then uses your `model` if you set one, else `small`, which it may have to download first.
- **Any other CUDA failure on Windows:** the same switch to the processor.
- **Any other CUDA failure on Linux:** no switch. The Receiver does not start, or the Dictation fails with an error.
- **You added an NVIDIA GPU or driver after installing:** run the install command again, so it adds the CUDA libraries.
- **To choose yourself:** `device = "cpu"` always uses the processor. `device = "cuda"` always uses the GPU and never switches. Restart the Receiver after a change.

The log names the engine, model and device in use. Macs do not use CUDA; see [Speech engine on macOS](#speech-engine-on-macos).

---

## Why This Architecture Exists (The iOS Lock-Screen Limit)

The natural first idea for phone-to-laptop dictation is a laptop-side Trigger: "press a laptop key -> phone wakes up and starts listening immediately." On iOS (18 through 26+), Apple blocks that at the OS level:

- Background APNs pushes cannot activate a recording `AVAudioSession` (`cannotStartRecording` / `cannotInterruptOthers`).
- Push notifications never auto-expand into a text input box or trigger Shortcuts automatically.
- Buttons in Live Activities and Lock Screen widgets [work only after Face ID or the passcode](https://developer.apple.com/documentation/widgetkit/adding-interactivity-to-widgets-and-live-activities).

/voice for terminal works *within* iOS's documented lock-screen capabilities instead of fighting them:

1. **Phone-initiated, zero-unlock capture:** iOS 18's `AudioRecordingIntent` + `LiveActivityIntent` with `authenticationPolicy = .alwaysAllowed` lets the physical **Action Button** or a bottom-corner **Lock Screen `ControlWidget`** start a Dictation in the background while the iPhone remains locked and no app UI opens.
2. **One-press flow with silence auto-stop:** Recording stops automatically after ~10 seconds of silence, without a tap (or on a second press or **Stop** in the Live Activity, for which iOS may ask for Face ID or the passcode; up to 5 minutes), and the app sends a small 16 kHz mono AAC (`.m4a`) Clip to the Receiver over HTTPS (your Wi-Fi first, Tailscale if configured) and updates/dismisses the Lock Screen Live Activity.
3. **Optional laptop nudge Trigger:** If you still want to start from the laptop, a Hyprland keybind or the Receiver's global shortcut on macOS and Windows can send a high-priority `ntfy` chime ("Speak now") to your iPhone. The notification never starts the microphone itself; by default (`ntfy_click_url = "voice-for-terminal://dictate"`), tapping it opens the /voice for terminal app and starts a Dictation immediately.
4. **Local Whisper + automatic paste:** The Receiver makes the Transcript on your computer with Whisper (`large-v3-turbo` on an NVIDIA GPU or on Apple Silicon with macOS 14+, `small` on the processor) and pastes it as UTF-8 text:
   - **Windows:** `Ctrl+V`, or `Shift+Insert` for terminals that need it.
   - **macOS:** `Cmd+V`.
   - **Omarchy:** `omarchy-clipboard-paste-text --universal` (`Ctrl+Shift+V` in terminals, `Ctrl+V` elsewhere).
   - **Hyprland and other Wayland desktops that accept `wtype` key presses:** `wl-copy` + `wtype` (`Shift+Insert`). On [GNOME and KDE Plasma](#pasting-on-linux) you paste by hand.

   It turns line breaks and other control characters into spaces and never presses Enter, so coding prompts land cleanly in Claude Code for review before submission.

---

## Architecture

```mermaid
flowchart LR
    subgraph LaptopShortcut["Optional Laptop Trigger"]
        HK["Hyprland Keybind / macOS & Windows Shortcut"] --> NTFY["voice-for-terminal-notify (ntfy)"]
    end

    subgraph iPhone["iPhone (/voice for terminal App)"]
        AB["Action Button / Lock Screen Control / App Shortcut"] --> INT["AudioRecordingIntent + LiveActivity"]
        DL["Tap ntfy Link (voice-for-terminal://dictate)"] --> REC
        INT --> REC["AVAudioRecorder (16 kHz mono AAC .m4a + silence stop)"]
    end

    NTFY -. "Chime cue only (never starts mic)" .-> AB
    NTFY -. "Default tap link (ntfy_click_url)" .-> DL

    subgraph Tailnet["Anywhere (needs Tailscale)"]
        TS["tailscale serve (HTTPS / Let's Encrypt)"]
    end

    subgraph Laptop["Your Computer (Windows, macOS or Linux)"]
        LAN["HTTPS on the Wi-Fi (self-signed, pinned, :8766)"]
        SRV["Receiver (voice-for-terminal-server, 127.0.0.1:8765)"]
        WH["Local Whisper (faster-whisper or MLX)"]
        PASTE["Clipboard + paste key for this system"]
        WIN["Focused Window (Claude Code / Terminal / Editor)"]
    end

    REC -- "POST /dictate (Bearer token, audio/mp4), Same Wi-Fi" --> LAN
    REC -. "Anywhere (optional)" .-> TS
    LAN --> SRV
    TS --> SRV
    SRV --> WH
    WH --> SRV
    SRV --> PASTE
    PASTE --> WIN
    SRV -- "200 OK {text}" --> LAN
```

### Repository Layout

- [`install.sh`](install.sh) - One-line installer, upgrader and uninstaller (`--uninstall`, `--uninstall --purge`) for the Linux and macOS Receiver.
- [`install.ps1`](install.ps1) - One-line installer, upgrader and uninstaller (`-Uninstall`, `-Uninstall -Purge`) for the Windows Receiver.
- [`laptop/`](laptop/) - The Python Receiver (HTTP endpoints, the Wi-Fi HTTPS listener with its self-signed certificate and mDNS announcement, a firewall helper, local MLX Whisper and `faster-whisper` engines, Wayland, macOS and Windows paste helpers), `ntfy` nudge Trigger script, terminal QR Pairing helper (`voice-for-terminal-pair`), laptop-microphone demo client, Turkish accuracy benchmark (`benchmarks/` holds its run summaries), systemd user unit, and unit tests.
- [`ios/`](ios/) - SwiftUI iPhone app (`AudioRecordingIntent`, `AppShortcutsProvider`, `voice-for-terminal://dictate` deep link, in-app Pairing QR scanner, Lock Screen `ControlWidget`, round Lock Screen widget, Live Activity, silence detection). See [`ios/README.md`](ios/README.md) for the iOS half.
- [`docs/`](docs/) - [Support](docs/support.md), [Privacy Policy](docs/privacy.md), [problems already solved](docs/solved-problems.md) and the [Pairing payload examples](docs/pairing-payload-examples.json) that both test suites use.
- `.github/workflows/` - CI workflows (including macOS runner builds for the iOS app).

### Shared HTTP Contract

| Endpoint | Auth | Request | Response |
| --- | --- | --- | --- |
| `GET /health` | None | Empty. Optional header `X-Voice-For-Terminal-Challenge: <value>` asks the Receiver to show that it is the paired one, see [Paired Receiver check](#paired-receiver-check) | `200 {"ok": true}`, with the header `200 {"ok": true, "answer": "<answer>"}`, or `400` when the value is not 22 to 86 Base64 characters (16 to 64 bytes), with or without padding |
| `POST /dictate` | `Authorization: Bearer <token>` | The Clip as a raw `audio/mp4` body (AAC `.m4a`, any sample rate or channel count, resampled to 16 kHz mono by the Receiver; max 25 MB and 30 minutes; the app itself stops recording at 5 minutes). The Receiver reads MP4/M4A, WAV and MP3 files and no other format. Optional header `X-Voice-For-Terminal-Language: tr` or `X-Voice-For-Terminal-Language: en` overrides config `language` for that Dictation; omit it to use the Receiver's config default. Optional header `X-Voice-For-Terminal-Clip: <id>` names the Clip, see [One Clip, one paste](#one-clip-one-paste) | `200 {"text": "<Transcript>", "pasted": true}`, or the snippet text when the Transcript is a saved trigger phrase. `pasted` is `false` when the text was not pasted, and is left out when `paste_enabled` is off |

Error status codes on `POST /dictate`:
- `401` - Missing, malformed, or wrong bearer token.
- `400` - Empty body, missing/invalid `Content-Length`, undecodable audio payload, audio longer than 30 minutes, an `X-Voice-For-Terminal-Language` header other than `tr` or `en`, or an `X-Voice-For-Terminal-Clip` header that is not 1 to 100 letters, digits, `.`, `_` or `-`.
- `413` - Request body exceeds the 25 MB limit.
- `503` - Whisper model initialization failed, or the Transcript could not be made.

#### One Clip, one paste

- **A client that left gets no late paste.** If the connection closes before the paste, the Receiver does not paste. If the network just disappears, the Receiver cannot see that and may still paste.
- **The same Clip is pasted at most once.** The app sends the Clip's file name as its id in `X-Voice-For-Terminal-Clip`, and the same id again with **Send Again**, over either listener. The Receiver keeps the Transcripts of the last 1,000 completed ids for one hour after their last request finishes, in memory only, and keeps any that a request is still using. For an id it knows, it does not make the Transcript again: it waits for one that is still being made, pastes one that was not pasted yet, and only returns the text of one that was. One exception: if a paste tool pastes but then reports an error or takes longer than 5 seconds, the Receiver counts that as not pasted.
- **Failed and empty Transcripts are not kept**, and neither is anything from a client without an id: its text is dropped if it leaves before the paste.
- **After a Receiver restart** the memory is empty, so **Send Again** makes the Transcript again and pastes it, also if it was pasted before the restart.

#### Paired Receiver check

The app sends 32 new random bytes in Base64 with `GET /health`, without the token. The answer is the Base64 HMAC-SHA256 with the token as key over these three lines, joined by a line feed: `voice-for-terminal paired receiver v1`, the value as it was sent, and the host name the phone asked for, in lower case and without the port. It is therefore good for one value, one host name and this purpose only, and needs no clock and no memory in the Receiver, so any number of phones can ask.

The app asks before every upload, also with **Send Again**, and during **Test Connection**, on both routes. It sends the token and the Clip only after that, on the same route. Once a Receiver has given the right answer, the app expects it until the next Pairing: without it, the app sends nothing, keeps the Clip as an Unsent Clip and says so. A Receiver that has never answered in this Pairing, for example an older version, works without it.

#### Listeners

| Listener | Address | Used for |
| --- | --- | --- |
| Plain HTTP | `127.0.0.1:8765` (`host`, `port`) | This laptop only: health checks and `tailscale serve`. Never reachable from the network. |
| HTTPS | `0.0.0.0:8766` (`lan_port`) | Your phone on the same Wi-Fi. TLS uses a self-signed certificate that the installer creates once per laptop. `POST /dictate` still needs the bearer token. |

The receiver announces the HTTPS listener with mDNS / DNS-SD (pure Python, no avahi needed) as service type `_voice-term._tcp.local.`. The service is named `vft-<id>`, where `<id>` is 8 hex characters derived from the certificate's public key, so its host name is `vft-<id>.local`. The TXT record carries `v=2` and the certificate fingerprint `fp`. The phone resolves that name every time it connects, so a changed IP address needs no new pairing.

#### Pairing Payload

`voice-for-terminal-pair` prints a QR code holding one compact JSON object, and the iOS app's **Scan pairing code** reads it. Version 2 (written by this release):

| Key | Type | Meaning |
| --- | --- | --- |
| `v` | number | Payload version, `2`. |
| `host` | string | The laptop's mDNS name, for example `vft-1a2b3c4d.local`. Must end in `.local`. |
| `port` | number | HTTPS port, `1` to `65535` (default `8766`). |
| `fp` | string | Lowercase hex SHA-256 of the laptop's DER certificate (64 characters). The app trusts only a certificate with exactly this fingerprint. |
| `token` | string | Bearer token for `POST /dictate`. |
| `ts` | string, optional | The `https://` URL from `tailscale serve`. Present only when Tailscale serve is set up. |

Example (all values are made up):

```json
{"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"abababababababababababababababababababababababababababababababab","token":"example-token","ts":"https://laptop.example.ts.net"}
```

Version 1 (`{"v":1,"url":"https://<laptop>.<tailnet>.ts.net","token":"..."}`, Tailscale only) is still accepted by the app. Anything else, including a missing or malformed field, is rejected as a whole. The laptop tests and the iOS tests both run against the same examples in [`docs/pairing-payload-examples.json`](docs/pairing-payload-examples.json).

How the app connects: it tries the same-Wi-Fi address first and rejects any certificate other than the paired one, with no fallback to plain HTTP or to system trust. If it cannot reach the laptop that way and a `ts` URL was paired, it uses Tailscale. It moves on only when the laptop cannot be reached. A laptop that answers with an error (for example `401`) is never retried elsewhere. The app does not follow redirects. Before it sends the token, it does the [Paired Receiver check](#paired-receiver-check).

---

## Measured Numbers

### Latency & VRAM

Measured locally on an **ASUS TUF F15** (Intel Core i5-10300H, **NVIDIA GeForce GTX 1650 Mobile 4 GiB**, Arch Linux / Omarchy) against a temporarily running `voice-for-terminal-server --no-paste` on `127.0.0.1` using `faster-whisper` (`large-v3-turbo`, `device = "cuda"`, `compute_type = "int8"`, `vad_filter = true`).

| Metric | Measured Value | Notes |
| --- | --- | --- |
| Idle GPU VRAM baseline | `42 MiB` | GTX 1650 idle (Intel iGPU drives Hyprland) |
| VRAM after model load | `897 MiB` (`+855 MiB`) | `large-v3-turbo` INT8 weights in VRAM |
| Peak VRAM during inference | `1133 MiB` (`+1091 MiB`) | `nvidia-smi` sampled every 50 ms during requests; leaves ~2.9 GiB free on a 4 GiB GPU |
| Receiver cold start (cached model) | `4.13 s` | Process start until `/health` returns `200` |
| First `POST /dictate` (warmup) | `4.07 s` (4068 ms) | 7.82 s mono 16 kHz AAC Clip (55 KB), auto-detect |
| Warm median `POST /dictate` (auto-detect) | `3.68 s` (3682-3689 ms) | Runs 2-4; language ID runs its own encoder pass before decoding (`~1.73 s`, the gap to the `language = "tr"` row) |
| Warm median `POST /dictate` (`language = "tr"`) | `1.95 s` (1949-1965 ms) | Runs 2-4; skips the language-ID pass while keeping English dev terms |
| Pure English Clip (auto-detect) | `3.61 s` (3607-3620 ms) | Median of 4 warm runs; 5.47 s mono 16 kHz AAC Clip (37 KB) |

*(Why INT8 instead of FP16 on GTX 1650: the Turing TU117M GPU has no FP16 Tensor Cores. In the same benchmark, `compute_type = "float16"` took `15.47 s` (warm median) and `1935 MiB` peak VRAM, whereas `int8` ran 4.2x faster with 41% less VRAM.)*

### Turkish Speech Accuracy

Measured through the Receiver's own `WhisperTranscriber` + `sanitize_for_paste` path using [`laptop/voice_for_terminal/bench_accuracy.py`](laptop/voice_for_terminal/bench_accuracy.py) on a fixed, seeded 100-utterance subset of **Google FLEURS `tr_tr` (`test` split, CC-BY-4.0)** downloaded at run time (never committed), plus a small **synthetic** mixed Turkish + English set. Raw run summaries: [`laptop/benchmarks/fleurs_tr_tr_summary.json`](laptop/benchmarks/fleurs_tr_tr_summary.json), [`laptop/benchmarks/mixed_tr_en_summary.json`](laptop/benchmarks/mixed_tr_en_summary.json).

| Metric | Measured Value | Details |
| --- | --- | --- |
| **Word Error Rate (WER)** | **`5.77%`** | FLEURS: `1,692` hits, `86` sub, `6` del, `11` ins (`1,784` ref words; `52/100` exact-match utterances) |
| **Character Error Rate (CER)** | **`1.56%`** | FLEURS: `13,395` hits, `85` sub, `65` del, `61` ins (`13,545` ref chars) |
| **Mixed TR+EN WER / CER (synthetic TTS speech)** | **`14.74%`** / **`5.12%`** | `18` fixed sentences (`14` Turkish with English tech terms, `4` English), `83.1 s` audio: `133` word hits, `21` sub, `2` del, `0` ins (`156` ref words; `5/18` exact-match utterances, all `4` English ones exact) |
| Dataset & subset | `google/fleurs` `tr_tr` `test` (`n = 100`) | Pinned rev `70bb2e84b976b7e960aa89f1c648e09c59f894dd`, `--seed 42` (`95` unique sentences, `21.4 min` audio, CC-BY-4.0) |
| Model & decoding | `large-v3-turbo`, `int8`, `language = ""` | `bench_accuracy.py` defaults, without the example config's `initial_prompt` (`vad_filter = true`, `beam_size = 5`, `condition_on_previous_text = false`, `initial_prompt = ""`) |
| Device & hardware | `device = "cpu"` (Intel Core i7-7820HQ, 4 logical CPUs, Linux x86_64) | Measured on CPU with the same model and `int8` quantization; GPU vs. CPU changes latency, not Transcript accuracy (`1.58x` RTF on CPU for FLEURS) |

- **Text normalization (`turkish_lower_no_punct_v1`):** Applied identically to reference texts and Transcripts before `jiwer` scoring: Unicode NFC -> Turkish-aware lowercasing (`İ` -> `i`, `I` -> `ı`, `.lower()`, strip stray combining dot `U+0307`) -> remove apostrophes (`'`, `’`, `‘`, `ʼ`) so Turkish proper-noun suffixes remain attached to their stem -> replace remaining Unicode punctuation/symbols with spaces -> collapse whitespace.
- **Mixed TR+EN set is synthetic:** No open-license Turkish-English code-switching speech benchmark with reference texts was available, so the reference sentences are fixed in `MIXED_TR_EN_SENTENCES` in `bench_accuracy.py` and synthesized at run time with `edge-tts` (`tr-TR-AhmetNeural`, `tr-TR-EmelNeural`, `en-US-AriaNeural`, `en-US-GuyNeural`); no audio is committed. Synthetic speech is cleaner than real speech (no noise, accents or disfluencies), so this number is optimistic. Most remaining errors are English terms that the Turkish TTS voices pronounce with Turkish phonetics and Whisper then spells that way (e.g. `Claude Code` -> `klot kodu`, `shortcut` -> `şortçu`). It is scored through the same normalization and WER/CER path, model and settings as FLEURS. The vocabulary `initial_prompt` in `laptop/config.example.toml` was not benchmarked; it lists several of these terms and is expected to help them. `edge-tts` voices may change server-side, so a rerun can differ slightly.
- **Reproduce locally:**
  ```bash
  uv pip install --python ~/.local/share/voice-for-terminal/.venv/bin/python -e 'laptop[bench]'
  ~/.local/share/voice-for-terminal/.venv/bin/python -m voice_for_terminal.bench_accuracy fleurs \
    --limit 100 --seed 42 --device cpu --compute-type int8 \
    --output laptop/benchmarks/fleurs_tr_tr_summary.json
  ~/.local/share/voice-for-terminal/.venv/bin/python -m voice_for_terminal.bench_accuracy mixed \
    --device cpu --compute-type int8 \
    --output laptop/benchmarks/mixed_tr_en_summary.json
  ```

### Turkish + English Transcript Sample

Benchmarked using synthesized 16 kHz mono AAC (`.m4a`) Clips (`edge-tts` `tr-TR-AhmetNeural` and `en-US-AriaNeural`) with `initial_prompt = "Claude Code, Hyprland, Wayland, Tailscale, GitHub, branch, commit, pull request, shortcut"`:

- **Mixed TR+EN input:** `"Bu branch'te Claude Code için yeni bir shortcut ekleyelim, sonra Tailscale üzerinden commit edip pull request açalım."`
  - **Auto-detected:** `tr` (`prob = 1.00`)
  - **Transcript:** `"Bu brançta Claude Code için yeni bir shortcut ekleyelim, sonra Tailscale üzerinden commit edip pull request açalım."`
  - **Notes:** Preserves `Claude Code`, `shortcut`, `Tailscale`, `commit`, `pull request`, and the sentence's Turkish characters (`ç, ı, ü`). Because the test Clip was generated with a Turkish-only TTS voice that pronounces `"branch'te"` phonetically, that English word drifted to `"brançta"`; natural bilingual human speech typically yields cleaner English loanwords.
- **Pure EN input:** `"Run the unit tests and open a pull request on GitHub when CI turns green."`
  - **Auto-detected:** `en` (`prob = 1.00`)
  - **Transcript:** `"Run the unit tests and open a pull request on GitHub when CI turns green."`

---

## Receiver Setup (macOS)

### Install on macOS

Needs macOS 13 Ventura or newer. Run this in Terminal on the Mac itself (not over SSH), as your normal user (not root):

```bash
curl -fsSL https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.sh | bash
```

You do not need Python, git or Xcode tools: the installer uses only ready-made packages and never builds one from source, so Intel Macs and macOS 13 may get older versions of some packages. If there is no complete set for your Mac, it stops with one clear line. A complete set exists for both (checked with uv's resolver in December 2026). Install, Pairing and Dictation work on an Intel Mac with macOS 13.

The installer:

- Refuses macOS older than 13 with a clear message, before changing anything.
- Refuses to replace a git checkout or unrelated files in `~/.local/share/voice-for-terminal`.
- Downloads the source and installs [`uv`](https://docs.astral.sh/uv/) if you have none (into `~/.local/share/voice-for-terminal/runtime/uv`, no change to your shell profile). `uv` then provides a private Python 3.12 (`~/.local/share/voice-for-terminal/runtime/python`) and the Receiver's virtualenv (`~/.local/share/voice-for-terminal/.venv`).
- Creates `~/.config/voice-for-terminal/config.toml` with a generated bearer token and the Receiver's certificate once, as on Linux.
- Starts the Receiver at login with a per-user LaunchAgent (`~/Library/LaunchAgents/voice-for-terminal.plist`, log in `~/Library/Logs/voice-for-terminal/receiver.log` with one older part in `receiver.log.1`, about 5 MB each at most, speech model cache in `~/Library/Caches/voice-for-terminal`). It then checks that the restarted LaunchAgent itself is running, and that it, not a stale process on the port, answers `/health`, before reporting ready.
- Explains the incoming-connections prompt macOS may show the first time your iPhone connects: choose **Allow**. If you chose **Deny**, open **System Settings > Network > Firewall > Options** and allow incoming connections for the Python listed there. The installer itself changes no firewall setting on a Mac.
- On macOS 15 and newer, explains the question whether `python3` or `python3.12` may find devices on your local network: choose **Allow**, because without it your iPhone cannot find the Mac over **Same Wi-Fi**. If you chose **Don't Allow**, see [Support](docs/support.md#connection-test-fails-test-connection).
- Explains the Accessibility permission pasting needs and names the Python to switch on. macOS ties that permission to the exact Python file, so re-running the installer keeps the same Python and your earlier choice still applies. If an upgrade has to change the Python, macOS needs your permission once more: the installer names the old and the new entry, and you switch the old one off and the new one on.
- Offers a shortcut that sends a 'speak now' notification to your iPhone (up to five choices plus Skip, `Cmd+Ctrl+V` by default) and saves it as `start_dictation_shortcut` in `config.toml`; re-running keeps your choice, and a run with no terminal available uses the default (the `curl | bash` command above still asks you in Terminal). The Receiver registers it globally and pressing it sends the 'speak now' notification, so it needs `ntfy_topic_url` (the Receiver log says so when it is empty).
- Puts the command `voice-qr`, which shows the Pairing QR code again, into `~/.local/bin`, and asks before it changes your PATH; see [Supported Systems](#supported-systems).
- Runs the speed check to show the expected seconds per Dictation, sets up **Anywhere (needs Tailscale)** with Tailscale Serve if Tailscale is installed and signed in (**MagicDNS** and **HTTPS Certificates** must be on in the [Tailscale admin console](https://login.tailscale.com/admin/dns)), and shows the Pairing QR code. If Tailscale needs operator permission for this, the installer explains it and asks first: after a **yes** it runs `sudo tailscale set --operator` for your account (`sudo` may ask for your password), which may then manage Tailscale on this computer without `sudo`. Enter means no, and so does a run with no terminal: the installer then prints the command and goes on, and Pairing covers your Wi-Fi only. If Tailscale prints a link to turn on Serve, open it: after two minutes the installer goes on, and Pairing covers your Wi-Fi only. To take the permission back, run `sudo tailscale set --operator=""`.

**Anywhere (needs Tailscale):** to add it later, install Tailscale on the Mac and the iPhone, sign in to the same account, turn on **MagicDNS** and **HTTPS Certificates**, run the install command again and scan the new Pairing QR code.

**Upgrade:** re-run the same command. It keeps your config, bearer token, certificate and Python. If the update stops before its packages are in, the installer puts the version from before back. The settings in `config.toml` are the same on every system; see [Key Settings](#key-settings).

### Receiver Commands on macOS

```bash
# Stop (it starts again at your next login)
launchctl bootout gui/$(id -u)/voice-for-terminal

# Start again after a stop
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/voice-for-terminal.plist

# Restart while it runs, for example after editing config.toml
launchctl kickstart -k gui/$(id -u)/voice-for-terminal

# Check: prints {"ok": true} once the speech model is loaded
curl http://127.0.0.1:8765/health

# Read the log
tail -n 50 ~/Library/Logs/voice-for-terminal/receiver.log

# Show the Pairing QR code again (add --show-token to also print the bearer token)
voice-qr
```

### Uninstall on macOS

```bash
# Keep your Pairing settings (config, certificate and bearer token)
bash ~/.local/share/voice-for-terminal/install.sh --uninstall

# Or remove everything, also your global word list and snippets (dictionary.txt)
bash ~/.local/share/voice-for-terminal/install.sh --uninstall --purge
```

Both also remove the LaunchAgent and the `voice-qr` command with its PATH line. [Uninstall](#uninstall) lists what each one keeps, and how to purge after a plain uninstall. macOS keeps the Accessibility and Firewall entries; remove them in System Settings if you want them gone.

### Pasting on macOS

The Receiver copies each Transcript to the clipboard and sends `Cmd+V`, pressing whichever key types `v` on your current keyboard layout (Turkish F and Dvorak included). It turns control characters, line breaks included, into spaces and never presses Enter. Sending the keystroke needs Accessibility access for the Receiver's Python in **System Settings > Privacy & Security > Accessibility**. macOS calls it `python3` or `python3.12`. This is /voice for terminal: a private copy that only it uses. Switch it on once. The same name appears if macOS asks about incoming connections: choose **Allow**. The Receiver asks macOS for access the first time a paste is blocked. While access is missing, it logs which Python entry to switch on and leaves the Transcript on the clipboard for you to paste by hand. If that Python is not in the list, click `+`, press `Cmd+Shift+G`, paste the full path the installer printed (the log names it too), and choose **Open**. After you switch it on, the next Dictation should paste; if not, restart the Receiver.

### Speech engine on macOS

On Apple Silicon with macOS 14 or newer, the Receiver uses MLX Whisper with the multilingual [large-v3-turbo model](https://huggingface.co/mlx-community/whisper-large-v3-turbo) in FP16. The first run downloads about 1.6 GB. If that download stops, the Receiver tries it again every 10 seconds. If MLX fails to load, the Receiver logs the error and uses `faster-whisper` on the processor with `int8` (your `model` if `faster-whisper` can load it, else `small`). Set `engine = "mlx"` to require MLX and see any startup error directly.

Intel Macs and Apple Silicon Macs with macOS 13 use `faster-whisper` on the processor with the smaller multilingual `small` model, a download of about 0.5 GB. Mixed Turkish and English may be less accurate on the smaller model. Both engines accept `tr` and `en` for a single Dictation. For mixed speech, leave `language = ""` and omit the language header.

This README has no speed figures for a real Intel Mac. The installer prints the expected seconds per Dictation. To measure again, or to compare the `base` model from a repository checkout, use native Python 3.12:

```bash
python3.12 -m venv laptop/.venv
laptop/.venv/bin/python -m pip install --only-binary :all: ./laptop
laptop/.venv/bin/voice-for-terminal-speed --config /dev/null
```

The speed check uses the bundled sample Clip with default settings and never pastes. On Intel, look for `engine=faster-whisper model=small device=cpu`. To compare `base`, put `model = "base"` in a TOML file and pass its path to `--config`. The maintainer will keep `small` if it takes about five seconds or less on the Intel Mac running macOS 13 and switch to `base` if it takes longer.

## Receiver Setup (Windows)

Needs 64-bit Windows 10 or newer with the [Microsoft Visual C++ Runtime](https://aka.ms/vs/17/release/vc_redist.x64.exe). You do not need Python or git: the installer brings its own Python. If the runtime is missing, the installer stops and says so; installing it may need an administrator. For the same Wi-Fi, first set your Wi-Fi to **Private network** in Windows (**Settings > Network & internet**, then your Wi-Fi). Then paste this into a normal PowerShell window, not one running as administrator:

```powershell
irm https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.ps1 | iex
```

The command works the same from any folder. It installs the Receiver for your Windows account, starts it now and at every logon without a window, prints the expected seconds per typical Dictation and shows the Pairing QR code. With an NVIDIA GPU, the first install downloads about 2.9 GB (1.3 GB of CUDA libraries and a 1.6 GB speech model), otherwise about 0.7 GB. Run the same command again to upgrade; it keeps your config, bearer token and certificate. If an upgrade fails or you stop it with `Ctrl+C` before the new Receiver starts, the installer tries to start the installed Receiver again and says whether it runs. If it does not, run the command again, which also replaces half-installed packages and a private Python that no longer runs. The settings in `config.toml` are the same on every system; see [Key Settings](#key-settings).

**Start-Dictation shortcut:** During install, the installer detects your keyboard layout and offers five layout-safe `Ctrl+Alt` shortcuts (avoiding `AltGr` characters and dead keys, `Ctrl+Alt+V` by default on English layouts, plus Skip), saving the choice as `start_dictation_shortcut` in `config.toml`. Re-running keeps your choice, and a non-interactive run picks the default. Once `ntfy_topic_url` is set in `config.toml` and the Receiver is restarted, it registers the shortcut globally without a tray app or administrator rights, and pressing it sends the `'speak now'` notification. Pasting stays automatic (`Ctrl+V`, or `Shift+Insert` for terminals that need it) across keyboard layouts with no prompt.

**Same Wi-Fi:** Windows Defender Firewall blocks your iPhone until an administrator allows the Receiver once. That takes two rules, both only for the Receiver's own program, on Private networks and from your local network: TCP port 8766 (`lan_port`) for the connection, and UDP port 5353 for the name lookup (mDNS) your iPhone sends first. The installer explains them, asks you, and then Windows asks for one approval for both. If you say no, the install still finishes and prints the exact command to run later. You can also run the install command again and answer `y`.

- The rules do not apply while Windows treats your Wi-Fi as a Public network, so keep it on **Private network**.
- The administrator prompt that follows your `y` is safe to approve. Do not click **Allow** in Windows' own firewall prompt without an administrator account, because Windows then creates a rule that blocks the Receiver. If that happened, run the install command again and answer `y`: with the approval, it removes that rule too.

**Anywhere (needs Tailscale):** for use away from that Wi-Fi, on a network that blocks device-to-device traffic, or when you do not want the firewall rules: Tailscale needs none. Install it on the computer and the iPhone and sign in to the same account. Turn on **MagicDNS** and **HTTPS Certificates** in the [Tailscale admin console](https://login.tailscale.com/admin/dns). Then run `tailscale serve --bg http://127.0.0.1:8765` in PowerShell as administrator, and type `voice-qr` in a new, normal PowerShell window. The Pairing QR code then includes the Tailscale address; scan it with your iPhone, also if it was already paired.

**Administrator rights:** the install itself needs none, but both ways to connect need an administrator to approve something once: the firewall rules for Same Wi-Fi, or `tailscale serve` for Anywhere. Without that, your iPhone cannot reach this computer.

**PCs with several accounts:** one account on the PC can have the Receiver. When its logon task belongs to another account, or the installer cannot read whose it is, including when Windows hides the task from a normal window, installing and uninstalling stop before anything is changed and say what to do. To move the Receiver to your account, first uninstall it from the other one.

**The command `voice-qr`:** it shows the Pairing QR code again, in PowerShell and in cmd. The installer asks before it changes your PATH; see [Supported Systems](#supported-systems).

**Where pasting stops:** Windows does not let the Receiver press keys in a window that runs as administrator. The Transcript is on the clipboard, so paste it there by hand. In the classic console window, which Windows 10 uses by default, WSL and some other programs read the paste keys themselves, and the Receiver then does not press them: right-click in the window to paste, or use Windows Terminal. In both cases the app says "Not pasted".

### Receiver Commands on Windows

Use a normal PowerShell window:

```powershell
# Stop (it starts again at your next logon)
Stop-ScheduledTask -TaskName voice-for-terminal

# Start. To restart, for example after editing config.toml: stop, wait a few seconds, start
Start-ScheduledTask -TaskName voice-for-terminal

# Check: shows ok True once the speech model is loaded
irm http://127.0.0.1:8765/health

# Read the log
Get-Content -Tail 50 "$env:LOCALAPPDATA\voice-for-terminal\logs\receiver.log"

# Show the Pairing QR code again (add --show-token to also print the bearer token)
voice-qr
```

### Uninstall on Windows

`install.ps1 -Uninstall` and `install.ps1 -Uninstall -Purge` run straight from the web, like the install command:

```powershell
# Keep your Pairing settings (config, certificate and bearer token)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.ps1))) -Uninstall

# Or remove everything
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.ps1))) -Uninstall -Purge
```

- `-Uninstall` removes the Receiver, its logon task, its private Python and the `voice-qr` command with its PATH entry. It keeps your Pairing settings and word list, so a reinstall needs no new Pairing. It also keeps the speech models, the logs and the firewall rules.
- `-Uninstall -Purge` also removes all of those, including your global word list with its snippets (`dictionary.txt`; copy it elsewhere first if you want to keep it). Windows asks for administrator approval once if there are firewall rules to remove.

Neither touches your GPU driver, other Python installs or shared caches.

Both also remove the Receiver's Tailscale route, but only when the background configuration's HTTPS port 443 `/` handler still proxies to your Receiver. A route that another application now owns, or one that runs in the foreground, is left alone and reported. Other paths and ports are always kept. If the route cannot be checked or removed, for example because Windows wants administrator rights, the uninstall still finishes and prints the exact command to run in PowerShell as administrator. If Tailscale is stopped or signed out, its routes are left alone and the uninstall says so, so start it before you uninstall. If you use Anywhere, run the `tailscale serve` command again after a reinstall.

### Files on Windows

| What | Where |
| --- | --- |
| Config, bearer token and certificate | `%USERPROFILE%\.config\voice-for-terminal` |
| Private Python, packages and the `voice-qr` command | `%LOCALAPPDATA%\voice-for-terminal\app` |
| Speech models | `%LOCALAPPDATA%\voice-for-terminal\cache` (or your own `HF_HOME`, which is never removed) |
| Log | `%LOCALAPPDATA%\voice-for-terminal\logs\receiver.log`, and one older part in `receiver.log.1`; about 5 MB each at most |
| Logon task | `voice-for-terminal` in Task Scheduler |

## Receiver Setup (Linux / Wayland / Hyprland)

### Quick Install

Check the [Prerequisites](#prerequisites) first; if one is missing, the installer stops and names the package to install. On Hyprland without Omarchy or `uwsm`, also do [this step](#pasting-on-linux) after the install. Run as your normal desktop user (not root):

```bash
curl -fsSL https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.sh | bash
```

The installer automates the manual steps below:

- Checks prerequisites (Linux, Wayland session, `git`, `curl`, a systemd user session, `uv` or Python 3.11+, and a Wayland paste tool) and prints a clear fix if anything is missing. Tailscale is not required.
- Installs or upgrades the Receiver into `~/.local/share/voice-for-terminal`, selecting the `cuda` extra only when an NVIDIA driver is present.
- Creates `~/.config/voice-for-terminal/config.toml` (`chmod 600`) with a freshly generated bearer token if no config exists yet, keeping your existing settings.
- Creates the laptop's own TLS certificate once (EC P-256, valid 10 years) in `~/.config/voice-for-terminal/tls/`. The key is `chmod 600` in a `chmod 700` directory. Re-running the installer reuses the certificate, so already paired phones keep working.
- Saves a Start-Dictation shortcut once as `start_dictation_shortcut` in `config.toml` and, in an Omarchy or Hyprland session, offers to add a managed keybind; see [Optional Laptop Nudge Trigger](#5-optional-laptop-nudge-trigger-ntfy-chime).
- Puts the command `voice-qr`, which shows the Pairing QR code again, into `~/.local/bin`, and asks before it changes your PATH; see [Supported Systems](#supported-systems).
- Installs, enables, and starts `voice-for-terminal.service` as a systemd user unit, which serves HTTPS on your Wi-Fi (port `8766`) and announces itself on the network, then waits until that service itself is running and `/health` answers. If the service stops or crashes, or a stale Receiver still holds the port, the installer exits with an error instead of reporting ready.
- If a firewall is active, checks whether it blocks the Wi-Fi port. With `ufw` (the Omarchy default) it explains why, and after you answer **yes** at the prompt it runs `sudo ufw allow` for the private ranges `10.0.0.0/8`, `172.16.0.0/12`, and `192.168.0.0/16` only on that port. It never changes firewall rules without asking. When it cannot ask (no terminal), or with `firewalld`, it prints the exact commands for you to run instead. It does not detect other firewalls; see [Firewall](docs/support.md#firewall).
- Runs `voice-for-terminal-speed` to time the bundled sample Clip and print the expected seconds per typical Dictation, then runs `voice-for-terminal-pair` to show the Pairing QR code in the terminal.
- **Anywhere (needs Tailscale), optional:** only when Tailscale is installed and signed in, it also fronts the configured Receiver host and port with `tailscale serve --bg` (`http://127.0.0.1:8765` by default) and puts the resulting HTTPS URL in the Pairing QR code. If Tailscale needs operator permission for this, the installer explains it and asks first: after a **yes** it runs `sudo tailscale set --operator` for your account (`sudo` may ask for your password), which may then manage Tailscale on this computer without `sudo`. Enter means no, and so does a run with no terminal: the installer then prints the command and goes on, and Pairing covers your Wi-Fi only. If Tailscale prints a link to turn on Serve, open it: after two minutes the installer goes on, and Pairing covers your Wi-Fi only. To take the permission back, run `sudo tailscale set --operator=""`. If Tailscale is missing or the step fails, the installer says so and Pairing covers your Wi-Fi only. To add Tailscale later, run the install command again and scan the new Pairing QR code.
- Keeps an existing matching Tailscale root route and refuses to replace another application's root route on HTTPS port 443, printing the command you can run to replace it yourself. Other paths and ports are preserved.

`voice-for-terminal-pair` always includes the Wi-Fi address and certificate fingerprint. It adds the Tailscale URL only when `tailscale serve status --json` (including foreground routes) shows an HTTPS `/` handler whose proxy exactly matches the configured Receiver URL, with no upstream path suffix. Separate `/health`, `/health/`, `/dictate`, or `/dictate/` handlers keep Tailscale out of the Pairing QR code, even if they point to the same Receiver; inspect those handlers before changing them. Without a qualifying route, Pairing still works for your Wi-Fi and prints that Tailscale is not set up.

To pair, connect your iPhone to the same Wi-Fi as the laptop, open /voice for terminal, tap **Scan Pairing Code**, scan the Pairing QR code in the terminal, and tap **Save & Test** to save the Receiver address and bearer token. The first time the app connects, iOS asks to find devices on your local network; tap **Allow**. To pair another iPhone later, run:

```bash
voice-qr
```

To print the raw bearer token in plain text for manual entry, pass `--show-token`:

```bash
voice-qr --show-token
```

**Upgrade:** Re-run the same command to pull updates, reinstall, and restart the service while keeping your existing `~/.config/voice-for-terminal/config.toml`. If the update stops before its packages are in, the installer puts the version from before back and leaves your own changes in the checkout alone.

If that config sets `host` to anything other than a loopback address (for example `host = "0.0.0.0"`), the receiver and `voice-for-terminal-pair` now refuse to start until you set it back to `host = "127.0.0.1"`. Plain HTTP serves this laptop only; your phone on the same Wi-Fi uses the HTTPS listener on `lan_port`.

### Receiver Commands on Linux

```bash
# Stop (it starts again at your next login)
systemctl --user stop voice-for-terminal.service

# Start, or restart, for example after editing config.toml
# (after changing start_dictation_shortcut, run the install command again instead)
systemctl --user restart voice-for-terminal.service

# Check: prints {"ok": true} once the speech model is loaded
curl http://127.0.0.1:8765/health

# Read the log
journalctl --user -u voice-for-terminal.service -n 50 --no-pager

# Show the Pairing QR code again (add --show-token to also print the bearer token)
voice-qr
```

### Pasting on Linux

- **Omarchy** pastes with its own `omarchy-clipboard-paste-text`.
- **Hyprland and other desktops:** the Receiver needs `wl-copy` and `wtype`, and the desktop must accept key presses from `wtype`. GNOME and KDE Plasma [do not](https://github.com/atx/wtype/issues/34). There the Transcript is on the clipboard, and you paste it by hand. It is there too when only `wtype` is missing, or when the desktop's primary selection is switched off (in Sway `primary_selection disabled`), because many terminals paste from it. The app then says "Not pasted" and keeps the Clip under **Unsent Clips** for up to an hour, because it cannot know that you pasted it yourself.
- **Hyprland without Omarchy or `uwsm`:** the Receiver may not start after you log in, or may not paste, because systemd does not know your desktop session. Add this line to `~/.config/hypr/hyprland.conf`:

  ```ini
  exec-once = systemctl --user import-environment WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE && systemctl --user restart voice-for-terminal.service
  ```

  It takes effect at your next login. For the current session, run the part after `exec-once =` once in a terminal.

  Hyprland ignores `hyprland.conf` when `~/.config/hypr/hyprland.lua` exists, so run the same command from the autostart of that Lua config instead.

- **Sway and other desktops that do not start `graphical-session.target`:** nothing starts the Receiver at your next login until you add a command to your desktop's autostart. The installer prints that command.

### Uninstall

The installer removes the Receiver on Linux and macOS. Run one of these from any directory:

```bash
bash ~/.local/share/voice-for-terminal/install.sh --uninstall           # keeps your Pairing settings (config, certificate and token)
bash ~/.local/share/voice-for-terminal/install.sh --uninstall --purge   # removes those too
# or, without the local copy (for example to purge after a plain uninstall):
curl -fsSL https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.sh | bash -s -- --uninstall
curl -fsSL https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.sh | bash -s -- --uninstall --purge
```

- `install.sh --uninstall` stops and removes the service (the systemd user unit on Linux, the LaunchAgent on macOS), removes the Tailscale Serve root route, removes the `voice-qr` command and the PATH lines the installer added for it, and removes `~/.local/share/voice-for-terminal` (the Receiver and its virtualenv, on macOS also its private Python). It keeps `~/.config/voice-for-terminal` (config, certificate and bearer token), so installing again needs no new Pairing. On Linux it also keeps any Start-Dictation keybind this installer added; on macOS it also keeps the logs and the speech model cache. If the service cannot be stopped, it exits with an error and removes nothing.
- `install.sh --uninstall --purge` also removes `~/.config/voice-for-terminal`. If one of these folders, or a file directly in it, is a link (for example into a dotfiles folder), only the link is removed: the installer names what it points to, which is kept and may still hold the bearer token. On macOS it also removes the Receiver's logs (`~/Library/Logs/voice-for-terminal`) and its own speech model cache (`~/Library/Caches/voice-for-terminal`). On Linux it also removes downloaded benchmark data (`~/.cache/voice-for-terminal`) and any Start-Dictation keybind this installer added, and reminds you of the `ufw` rules to delete (below); the speech model stays in the shared Hugging Face cache (normally `~/.cache/huggingface`). It never touches that shared cache, a `uv` you installed yourself, other Python installs (on Linux also a Python that `uv` downloaded for the Receiver) or your other files.

On Linux and macOS, the uninstall removes the Tailscale route only when Tailscale is running and signed in, and the background configuration's HTTPS port 443 `/` handler still proxies to your Receiver. A route that another application now owns, or one that runs in the foreground, is left alone and reported. Other paths and ports are always kept.

`--purge` also deletes your global word list with its snippets (`~/.config/voice-for-terminal/dictionary.txt`). Copy it elsewhere first if you want to keep it. Word lists in your projects are never touched.

To do the same by hand on Linux, check `tailscale serve status --json` first. Only run the route-removal command below if the background configuration's HTTPS port 443 `/` handler still proxies to your Receiver (`http://127.0.0.1:8765` by default; use the host and port in your config if changed). Skip it if another application now owns that handler. For a route under `Foreground`, manage its removal through the process that owns that configuration. The explicit `--set-path=/` removes only the root handler, preserving other paths and ports ([Tailscale removal implementation](https://github.com/tailscale/tailscale/blob/main/cmd/tailscale/cli/serve_v2.go)).

Stop and remove the systemd user service, remove the verified Receiver route, and remove the `voice-qr` command and the install directory:

```bash
systemctl --user disable --now voice-for-terminal.service
rm -f ~/.config/systemd/user/voice-for-terminal.service
systemctl --user daemon-reload
tailscale serve --https=443 --set-path=/ off   # skip if you never used Tailscale
rm -f ~/.local/bin/voice-qr
rm -rf ~/.local/share/voice-for-terminal
```

If the installer added `voice-qr` to your PATH, delete the line that ends with `voice-qr command (managed by install.sh)` from your shell's start files. For Bash these are `~/.bashrc` and one of `~/.bash_profile`, `~/.bash_login` and `~/.profile`.

If the installer opened the Wi-Fi port in `ufw`, there are three rules commented `voice-for-terminal`. Remove them one at a time: `sudo ufw status numbered`, then `sudo ufw delete <number>`. The numbers change after each one.

If the installer added a Start-Dictation keybind, delete the block marked `voice-for-terminal Start-Dictation shortcut` from `~/.config/hypr/bindings.lua` (Omarchy) or `~/.config/hypr/hyprland.conf`. The uninstall does not remove what you added yourself, such as the `exec-once` line or `firewalld` rules.

Optionally, also remove your config, certificate, bearer token, and global word list with its snippets (`dictionary.txt`; copy it elsewhere first if you want to keep it):

```bash
rm -rf ~/.config/voice-for-terminal
```

### Prerequisites

- A Wayland session (X11 is not supported), `git`, `curl` and a systemd user session
- [`uv`](https://docs.astral.sh/uv/), or Python 3.11+ with `venv` (3.12 recommended; a very new version can lack ready-made packages, and then you need `uv`)
- **Same Wi-Fi** (default): iPhone and laptop on the same Wi-Fi, nothing extra to install
- **Anywhere (needs Tailscale)**, optional: Tailscale installed and signed in to the same account on both laptop and iPhone, with **MagicDNS** and **HTTPS Certificates** enabled in the Tailscale Admin Console (DNS tab), for dictating away from that Wi-Fi or on networks that block device-to-device traffic (guest and public Wi-Fi often do)
- Wayland paste tools: `omarchy-clipboard-paste-text` (built into Omarchy) **or** `wl-copy` (`wl-clipboard`) + `wtype`. The installer asks for both also on GNOME and KDE Plasma, where you paste by hand
- Optional for GPU acceleration: NVIDIA driver (`libcuda.so.1`); CUDA runtime libraries (`nvidia-cublas-cu12`, `nvidia-cudnn-cu12`) are installed inside the virtualenv with no system CUDA toolkit required.

### Manual Setup

Prefer to run each step yourself instead of using [`install.sh`](install.sh)? Follow steps 1-4 below:

#### 1. Install into a User Virtualenv

```bash
git clone https://github.com/s10ege/voice-for-terminal.git ~/.local/share/voice-for-terminal
uv venv --python 3.12 ~/.local/share/voice-for-terminal/.venv

# With NVIDIA CUDA support (recommended):
uv pip install --python ~/.local/share/voice-for-terminal/.venv/bin/python \
  -e "$HOME/.local/share/voice-for-terminal/laptop[cuda]"

# Or CPU-only:
uv pip install --python ~/.local/share/voice-for-terminal/.venv/bin/python \
  -e ~/.local/share/voice-for-terminal/laptop
```

#### 2. Configure Outside the Repository

Secrets, tokens, and Tailscale hostnames never belong in git. Copy the example config to `~/.config/voice-for-terminal/config.toml` and lock down its permissions. Skip this if you used the installer:

```bash
mkdir -p ~/.config/voice-for-terminal
cp ~/.local/share/voice-for-terminal/laptop/config.example.toml ~/.config/voice-for-terminal/config.toml
chmod 600 ~/.config/voice-for-terminal/config.toml

# Generate a random bearer token and set it as `token` in config.toml
# (the Receiver refuses to start while `token` is empty):
openssl rand -hex 32
```

#### Key Settings

The installer already made `config.toml` on every system. Edit that file; copying the example over it would delete your token.

Key settings in `~/.config/voice-for-terminal/config.toml` (on Windows, `%USERPROFILE%\.config\voice-for-terminal\config.toml`):

- `token` - Shared bearer token matching the iPhone app settings.
- `host` / `port` - Plain HTTP listener. Defaults to `127.0.0.1:8765`; `host` must stay a loopback address, so only this laptop (and `tailscale serve`) reaches it.
- `lan_port` - HTTPS listener for your Wi-Fi. Defaults to `8766` and must differ from `port`.
- `engine` - `"auto"` picks the speech engine for this computer, or set `"mlx"` (Apple Silicon on macOS 14+) or `"faster-whisper"`. The Receiver logs its engine, model and device choice at startup.
- `model` - Leave `""` to pick for this computer (`large-v3-turbo` on MLX or an NVIDIA GPU, `small` on the CPU). For MLX, use an MLX Whisper Hugging Face repository ID or local model directory. For `faster-whisper`, use a model name or a local CTranslate2 model directory. Older configs may call this `model_path`.
- `device` / `compute_type` - `faster-whisper` device (`"auto"`, `"cuda"` or `"cpu"`) and quantization (`"int8"`). Setting a device other than `"auto"` selects `faster-whisper` in automatic mode; leave it on `"auto"` for MLX. With `"auto"` the Receiver can switch from the GPU to the processor (with `int8`) when CUDA fails; [Graphics Card or Processor](#graphics-card-or-processor) says when.
- `language` - Leave `""` for automatic Turkish/English detection, or set `"tr"` to halve GTX 1650 latency when mostly speaking Turkish with English tech terms.
- `initial_prompt` - Vocabulary hints for mixed Turkish/English developer terms. Your word lists (below) are added after it; it is never changed or dropped.
- `ntfy_topic_url` / `ntfy_token` - Optional `ntfy` topic for the laptop nudge Trigger.
- `ntfy_click_url` - Notification tap link and **Record** button URL. Defaults to `"voice-for-terminal://dictate"`, which opens the /voice for terminal iOS app and starts a Dictation; set `""` for a notification cue only. ASCII only, so percent-encode other characters (`Yazı` as `Yaz%C4%B1`).
- `start_dictation_shortcut` - Optional global shortcut for the laptop nudge Trigger (the macOS and Windows Receivers, or the Linux installer's Hyprland keybind). See [`laptop/config.example.toml`](laptop/config.example.toml) for the format.

#### Word lists for names and technical words

Whisper spells your project names and commands better when it is given them as a hint. Write them in plain text files on this computer; the Receiver adds them to `initial_prompt` for every Dictation and never sends them anywhere.

- **Global list**, used everywhere: `~/.config/voice-for-terminal/dictionary.txt`, next to `config.toml`. Start from `laptop/examples/dictionary.txt`.
- **Project list**, optional and small: a file named `.voice-for-terminal.txt` in the project root. Start from `laptop/examples/project.voice-for-terminal.txt`.

Write one word or short term per line, up to 64 characters; longer lines are skipped. Blank lines and lines starting with `#` are ignored. A `[words]` header is optional; lines in other `[sections]` are not words.

```text
# ~/.config/voice-for-terminal/dictionary.txt
Claude Code
kubectl
çalıştır
```

#### Snippets for repeated prompts

The same two files can hold snippets: say a short trigger phrase and the Receiver pastes a longer saved text instead. Put them under `[snippets]`, one `trigger phrase => text to paste` per line. Blank lines and lines starting with `#` are ignored, as are lines without `=>` or with an empty trigger or text.

```text
[snippets]
code review checklist => Review this change for bugs, missing tests, unclear names and security problems.
commit message => Write a conventional commit message for the staged changes: a short subject, then a body that explains why.
```

- The whole Transcript must be the trigger. Case, extra spaces and trailing punctuation (`.` `,` `;` `:` `!` `?` `…`) are ignored, so "Commit message." matches; "write a commit message please" does not and is pasted as spoken.
- A project snippet replaces a global snippet with the same trigger. The project is found the way word lists find it (below); when the Receiver is unsure, only global snippets apply.
- Write each snippet on a single line, however long; a snippet cannot continue on the next line, and continuation lines are ignored. Enter is never pressed, so a coding agent never submits it by surprise. There is no rewriting, no variables and no commands: it is plain text for plain text.
- The trigger phrases are added to the end of the hint Whisper gets, which helps it write them the way you did. Triggers over 64 characters, or that do not fit after your words, still work but are left out of the hint.
- Copyable examples are in `laptop/examples/dictionary.txt` and `laptop/examples/project.voice-for-terminal.txt`.

#### Which project is open

When a Dictation arrives, the Receiver looks at the window that has the focus, finds the nearest `.voice-for-terminal.txt` at or above the directory open there, and merges its words with the global list: project words first, duplicates removed, about 400 characters in all because Whisper reads only a short hint. A long `initial_prompt` uses up that space; the log says how many words did not fit.

How the directory is found:

- **Hyprland**: a path in the window title that matches the working directory of a shell or program running in the window. Without a path in the title, those working directories alone.
- **Windows**: a full path to a folder or file in the window title, such as `C:\code\app`.
- **macOS**: a path to a folder or file in the window title, such as `~/code/app`. This uses the same Accessibility access as pasting.
- **Other Linux desktops**: not detected, so only the global list is used.

On Windows and macOS, set your terminal or shell to show the full path in the window title if it does not already. When the Receiver is unsure, it uses the global list only and never picks another project's list. It is unsure when:

- there is no focused window, or its title or processes cannot be read (on macOS, also when Accessibility access is missing);
- no directory is found, or it has no project file;
- the window title names more than one project, or on Hyprland a project that no shell or program in the window is in;
- the title has no path, and the shells and programs in the window are in different projects or one of them is outside the project (some terminals run all their windows as one program, so this can be another window);
- the window runs a terminal multiplexer (tmux, screen, zellij, herdr and similar) or `ssh`, because the shell you see there runs somewhere else.

The log says which project word list was applied and which snippet trigger was expanded. The Receiver never reads your source files and never edits your project; it only reads the files you write. Restarting is not needed after editing a list or its snippets.

#### 3. Create the Certificate and Open the Wi-Fi Port

Create the laptop's own certificate (the service also does this on first start, and it is reused afterwards):

```bash
~/.local/share/voice-for-terminal/.venv/bin/python -m voice_for_terminal.tls
```

If a firewall blocks the Wi-Fi port, check it and (after you confirm at the prompt) let the private ranges in:

```bash
~/.local/share/voice-for-terminal/.venv/bin/python -m voice_for_terminal.firewall
```

On `ufw` the equivalent manual commands are:

```bash
for range in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16; do
  sudo ufw allow from "$range" to any port 8766 proto tcp comment voice-for-terminal
done
```

Pair your iPhone with `~/.local/share/voice-for-terminal/.venv/bin/voice-for-terminal-pair` once the Receiver runs (step 4), as described in [Quick Install](#quick-install).

**Anywhere (needs Tailscale), optional.** To dictate away from that Wi-Fi or on a network that blocks device-to-device traffic, front the localhost Receiver with `tailscale serve` so iOS App Transport Security gets a valid Let's Encrypt certificate with zero ATS exceptions:

```bash
tailscale serve --bg http://127.0.0.1:8765
```

Then show the Pairing QR code again (`~/.local/share/voice-for-terminal/.venv/bin/voice-for-terminal-pair`), so it includes the Tailscale URL. Or check the URL with `tailscale serve status --json`, enter it and your bearer token manually in the iPhone app settings, tap **Save Token**, and tap Test Connection (`GET /health`).

#### 4. Run as a systemd User Service

Install the provided unit file from [`laptop/systemd/voice-for-terminal.service`](laptop/systemd/voice-for-terminal.service):

```bash
mkdir -p ~/.config/systemd/user
cp ~/.local/share/voice-for-terminal/laptop/systemd/voice-for-terminal.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now voice-for-terminal.service
```

Make sure your Wayland session exports `WAYLAND_DISPLAY` (and `HYPRLAND_INSTANCE_SIGNATURE` on Hyprland) to systemd user services (standard on Omarchy and `uwsm`; otherwise add the `exec-once` line from [Pasting on Linux](#pasting-on-linux) in Hyprland). After importing the environment into the current session, run `systemctl --user restart voice-for-terminal.service` so the running Receiver inherits it.

### 5. Optional Laptop Nudge Trigger (`ntfy` Chime)

This works on Windows, macOS and Linux. A laptop keybind can chime your iPhone when you are ready to talk. `ntfy_click_url` defaults to `"voice-for-terminal://dictate"`, so tapping the notification or its **Record** button opens the /voice for terminal iOS app and starts a Dictation immediately, including on iPhones without an Action Button. The notification itself does not start the microphone.

1. Install the `ntfy` app on your iPhone and subscribe to a private, unguessable topic (on `ntfy.sh` or your self-hosted `ntfy` server). Set its full URL in [`config.toml`](#key-settings), for example `ntfy_topic_url = "https://ntfy.sh/replace-with-unguessable-topic"`, and `ntfy_token` if the topic needs one. No restart is needed for this, except on Windows, where the Receiver takes the shortcut's keys at its start and only when `ntfy_topic_url` is set.
2. `ntfy_click_url` defaults to `"voice-for-terminal://dictate"` (already set in the config the installer writes), so tapping the notification or its **Record** button opens /voice for terminal and starts a Dictation immediately. Set `ntfy_click_url = ""` in `~/.config/voice-for-terminal/config.toml` if you want the notification to stay a cue to start a Dictation yourself.
3. On macOS, the Receiver provides the shortcut itself: choose it in [the installer](#install-on-macos) or set `start_dictation_shortcut` in `config.toml` and restart the Receiver. On Windows, choose it in [the Windows installer](#receiver-setup-windows) or set `start_dictation_shortcut` in `config.toml` (for example `"ctrl+alt+v"`) and restart the Receiver. On Linux, `install.sh` detects your keyboard layout, offers five choices plus Skip (`Super+Shift+V` by default), saves the choice as `start_dictation_shortcut` and, on Omarchy or Hyprland, offers to add a marked keybind (re-run it after changing or clearing the value; `--uninstall --purge` also removes the keybind). On other compositors, or when Hyprland uses `~/.config/hypr/hyprland.lua`, it prints the command to bind. Without a terminal to ask on, it saves the default and prints the command instead of adding a new keybind. To add a keybind by hand instead:

**Omarchy (`~/.config/hypr/bindings.lua`):**

```lua
o.bind("SUPER + SHIFT + V", "/voice for terminal nudge", "~/.local/share/voice-for-terminal/.venv/bin/voice-for-terminal-notify")
```

**Hyprland with `~/.config/hypr/hyprland.conf` (ignored when `hyprland.lua` exists):**

```ini
bind = SUPER SHIFT, V, exec, ~/.local/share/voice-for-terminal/.venv/bin/voice-for-terminal-notify
```

---

## Run the demo on the laptop

Try a full Dictation directly on a Linux laptop without an iPhone app installed yet. `voice-for-terminal-demo` records from your default laptop microphone using the same silence rules as the iPhone app (~10 s trailing silence auto-stop, 8 s no-speech cancel, 5-minute cap) and `POST`s the 16 kHz mono AAC (`.m4a`) Clip to the local Receiver's `/dictate` endpoint with your bearer token.

1. **Install or update:**
   - **Already installed** (`~/.local/share/voice-for-terminal` exists): pull the latest code and reinstall so the `voice-for-terminal-demo` command is created:

     ```bash
     git -C ~/.local/share/voice-for-terminal pull
     uv pip install --python ~/.local/share/voice-for-terminal/.venv/bin/python \
       -e "$HOME/.local/share/voice-for-terminal/laptop[cuda]"
     ```

     Without an NVIDIA GPU, leave out `[cuda]`.

   - **Fresh install:** Complete steps 1 and 2 in [Receiver Setup](#receiver-setup-linux--wayland--hyprland) (`laptop[cuda]` for NVIDIA GPU or `laptop` for CPU-only, plus `~/.config/voice-for-terminal/config.toml` with a non-empty `token`).

   Make sure one of `parec` (`pipewire-pulse` / `pulseaudio-utils`), `pw-record` (`pipewire-audio`), or `arecord` (`alsa-utils`) is on `PATH` for microphone capture.
2. **First-run model download:** On the very first launch, `faster-whisper` downloads the CTranslate2 model weights (~1.6 GB for `large-v3-turbo` on an NVIDIA GPU) to the local Hugging Face cache before `/health` becomes ready. Subsequent runs load from cache in a few seconds.
3. **Run the one command:**

   ```bash
   ~/.local/share/voice-for-terminal/.venv/bin/voice-for-terminal-demo
   ```

   You can also invoke it as `~/.local/share/voice-for-terminal/.venv/bin/python -m voice_for_terminal.demo`, and pass `--config /path/to/config.toml` or `--no-paste` (to print Transcripts without pasting into the focused window). `--no-paste` works only when the demo starts the Receiver itself, so stop a running one first (`systemctl --user stop voice-for-terminal.service`). To smoke-test without a microphone, pass `--wav ~/.local/share/voice-for-terminal/laptop/voice_for_terminal/samples/sample_dictation.wav --no-paste`.

4. **What to expect:**
   - If the Receiver is not already healthy on `GET /health`, `voice-for-terminal-demo` starts `voice_for_terminal.server` for you and waits for Whisper to finish loading (if a Receiver is already running, it reuses it).
   - When prompted, press **Enter** to start listening (switch focus to another window if you want the text pasted there), speak, and pause for ~10 seconds. Listening stops automatically, the Receiver makes the Transcript locally and pastes it into the focused window without pressing Enter (unless `--no-paste` is set), and the demo prints the Transcript and latency and prompts for the next Dictation.
   - While the demo terminal is focused (for example with `--no-paste`), press **Enter** while it is listening to end that Dictation early and send the Clip (like the phone's second press). When another window is focused for pasting, Enter goes to that window instead, so rely on the silence threshold below.
   - If you do not speak for 8 seconds, the Dictation is cancelled without sending a Clip and the demo returns to the prompt.
   - If listening never stops on its own (noisy mic or GPU fan), raise the silence threshold, for example `voice-for-terminal-demo --silence-threshold-db -35`.
5. **How to stop:** Type `q` and press **Enter**, or press **Ctrl+C** (or **Ctrl+D**). If `voice-for-terminal-demo` started the Receiver, it shuts the Receiver down cleanly on exit; an already-running Receiver is left running.

---

## iPhone Setup

### Get the App

1. **TestFlight (now, for early testing):** on your iPhone (iOS 18 or later), open the [TestFlight invite link](https://testflight.apple.com/join/PXwx12KZ), install Apple's free **TestFlight** app if asked, then install **/voice for terminal** from it.
2. **App Store (next, for the public launch):** the app is not there yet.

### Choose How Your iPhone Connects

- **Same Wi-Fi** (default): nothing extra to install. Your iPhone and computer are on the same Wi-Fi.
- **Anywhere (needs Tailscale):** for a Dictation away from that Wi-Fi, or on a network that blocks device-to-device traffic (guest and public Wi-Fi often do). Install Tailscale on both devices and sign in to the same account; see the [iOS requirements](ios/README.md#requirements).

A Pairing that includes both tries Same Wi-Fi first and uses Tailscale when it cannot reach your computer that way.

### Set Up the App

The iOS client lives in [`ios/`](ios/) and is built on GitHub Actions macOS runners (no local Mac required). After install, the app works on its own: it registers `voice-for-terminal://dictate` for notification taps, scans the Receiver's Pairing QR code from inside the app (**Scan Pairing Code**), and registers an App Shortcut (**Start Dictation**) that appears automatically in Siri, Spotlight, and the Action Button picker. See [`ios/README.md`](ios/README.md) for:

- Pairing the iPhone by scanning the Receiver's Pairing QR code (or, for **Anywhere (needs Tailscale)** only, by entering `https://<laptop>.<tailnet>.ts.net` and your bearer token manually)
- Setting up a Trigger on the **Lock Screen** (control or round widget), **Action Button**, or **Control Center**
- Recommended iOS Lock Screen privacy toggles so a Dictation can start without unlocking
- For maintainers: configuring the Apple Developer / TestFlight signing secrets in GitHub Actions

---

## Privacy & Security

- **Clips go straight from your phone to your Receiver:** Clips travel over your Wi-Fi in HTTPS to a certificate that only your laptop holds (the app pins its fingerprint from the Pairing QR code and rejects any other), or, with **Anywhere (needs Tailscale)**, over WireGuard-encrypted Tailscale HTTPS. They are decoded strictly in memory (`io.BytesIO`) without writing temporary files to disk. No relay server of the project is involved.
- **Transcripts are made locally:** Whisper runs locally on your laptop GPU/CPU with zero cloud STT APIs. The Receiver keeps the last Transcripts in memory for about an hour, so that **Send Again** does not paste twice, and never writes them to disk. On Linux, `wl-copy` uses a [temporary file](docs/privacy.md#data-stored-on-your-computer).
- **Defense in depth:** Even on your own Wi-Fi or tailnet, `POST /dictate` requires a constant-time verified `Authorization: Bearer <token>` header and rejects payloads over 25 MB. The plain HTTP listener only binds to loopback. The Wi-Fi listener is HTTPS only, and the installer opens the firewall only for private address ranges (Linux) or your local subnet on Private networks (Windows), each only after you agree. On macOS it changes no firewall setting.
- **The Receiver shows that it is the paired one:** before the app sends its token or a Clip, it asks the Receiver for an answer that needs the token of the Pairing. See [Paired Receiver check](#paired-receiver-check).
- **Local Network permission:** The app asks iOS for Local Network access only when it first connects to your Receiver on the Wi-Fi, to reach that one device.
- **Optional `ntfy` nudge carries no sensitive data:** If enabled, `voice-for-terminal-notify` sends only a fixed title and `"Speak now"` text plus the `ntfy_click_url` tap link (unless set to `""`) - no Clips, no Transcripts, and not the Receiver's bearer token. An `ntfy_token`, if you set one, goes only to your `ntfy` server. The tap link is published to your `ntfy` server, so keep secrets out of it.
- **No secrets in git:** Tailscale hostnames, bearer tokens, and `ntfy` URLs live strictly in `~/.config/voice-for-terminal/config.toml`, and the certificate key lives in `~/.config/voice-for-terminal/tls/` (on Windows, `%USERPROFILE%\.config\voice-for-terminal`). On Linux and macOS both files are `chmod 600`.
- **Policy & support:** See [Privacy Policy](docs/privacy.md) and [Support](docs/support.md).

---

## Engineering Notes & Design Choices

- **Why `faster-whisper` (CUDA INT8) over `whisper.cpp` (Vulkan Q5_0):** `whisper.cpp` Vulkan Q5_0 uses less VRAM (~600 MiB vs ~1133 MiB peak here), but compiling it from source requires `vulkan-headers` and a C++ toolchain. `faster-whisper` installs cleanly in a user-level Python virtualenv with bundled `nvidia-cublas-cu12` / `nvidia-cudnn-cu12` wheels (preloaded automatically in `voice_for_terminal/transcribe.py` so systemd works without `LD_LIBRARY_PATH` hacks), includes Silero VAD, and leaves ~2.9 GiB VRAM free on a 4 GiB GTX 1650.
- **Why Tornado `HTTPServer`:** [Tornado](https://www.tornadoweb.org/en/stable/httpserver.html) owns HTTP parsing, TLS handshakes, connection tracking and closing. It has no runtime dependencies and provides ready wheels for Windows, macOS and Linux on the Receiver's Python 3.11+ versions. It accepts our existing certificate and serves the local HTTP and network HTTPS listeners without changing Pairing, the phone or the installed service. We considered [aiohttp](https://docs.aiohttp.org/en/stable/web.html), which has a larger dependency tree and exposes connections to its application only after TLS completes, and [Cheroot](https://cheroot.cherrypy.dev/), whose thread and queue limits do not cap all open connections and whose close handling would need more custom code.
  The Receiver keeps the two routes, their token, language and Clip checks, and the memory for [One Clip, one paste](#one-clip-one-paste). A small admission check caps each listener at 32 connections, including unfinished TLS handshakes, and at 16 from one address; this computer's own address has no such share, because Tailscale passes on every phone's connection from there. Tornado closes connections that do not finish their handshake and headers within 10 seconds. An accepted Clip resets a 60-second idle timer on progress (no total upload time limit), while refused or non-POST bodies get one fixed 60-second deadline so trickled bytes cannot hold a slot open. A connection is closed 90 seconds after it opened, whatever it is doing, unless a Clip was accepted on it; the 90 seconds start again when its Transcript is ready, so a slow upload and a long transcription are never cut off. Transcription and paste run outside the HTTP event loop, so `/health` keeps answering during a long Dictation.
  Refused, valid HTTP bodies are discarded without buffering while Tornado drains them within that deadline before returning the existing JSON error, so a still-uploading phone can read the reply without a connection reset. Malformed HTTP framing is now rejected by the library, which may close an upload without a JSON reply. The installers already install runtime dependencies from the package metadata, including on upgrades; no installer changes are needed.
- **Why direct PyAV decoding instead of `faster_whisper.audio.decode_audio`:** Recent PyAV (`av>=17`) removed `metadata_errors` from `av.open()`, breaking `faster-whisper`'s internal helper. Decoding directly via `av.open(io.BytesIO(data))` + `av.AudioResampler` avoids that breakage, handles `.m4a` Clips with end-of-file `moov` atoms in memory without temp files, and cleanly distinguishes corrupt payloads (`400`) from inference errors (`503`).
- **Why clipboard paste instead of raw `wtype` keystrokes:** Typing raw characters with `wtype` breaks Turkish UTF-8 characters (`ç, ğ, ı, İ, ö, ş, ü`) on non-Turkish XKB layouts and turns newlines into accidental Enter presses in Claude Code's TUI. `omarchy-clipboard-paste-text --universal` (and the `wl-copy` + `wtype` `Shift+Insert` fallback) pastes UTF-8 safely without ever pressing Enter.

---

## Development & Tests

```bash
uv pip install --python ~/.local/share/voice-for-terminal/.venv/bin/python \
  -e 'laptop[dev]'
~/.local/share/voice-for-terminal/.venv/bin/pytest -v laptop/tests
```

## License

[MIT](LICENSE)
