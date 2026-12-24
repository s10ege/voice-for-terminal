# /voice for terminal Support

/voice for terminal is an open-source iOS client for dictating to your own self-hosted /voice for terminal laptop receiver. It also includes an in-app **Offline Mic Test** that works without any server.

## Getting the App

See [Get the App](../README.md#get-the-app) for the install link, instructions and launch status.

## Testing Without a Server

1. Open **/voice for terminal** on your iPhone. If the setup flow opens, tap **Skip**.
2. Under **Offline Mic Test**, tap **Start Mic Test** and allow Microphone access when prompted.
3. Speak and pause for about 10 seconds (or tap **Stop Mic Test**) to verify live level metering, silence auto-stop, and local playback.

## Common Setup & Troubleshooting

### Connection test fails (`Test Connection`)
- Check that the Receiver runs on your computer: [Is the Receiver running?](#is-the-receiver-running)
- **Same Wi-Fi** (default, nothing extra to install): confirm your iPhone and laptop are on the same Wi-Fi. Guest and public Wi-Fi often block device-to-device traffic, and a sleeping laptop does not answer.
- Open iOS **Settings -> Apps -> /voice** and make sure **Local Network** is on.
- Check that the computer's firewall lets your iPhone in: [Firewall](#firewall). On Windows, the Wi-Fi must also be set to **Private network**.
- On a Mac with macOS 15 or newer, open **System Settings > Privacy & Security > Local Network** and make sure `python3` or `python3.12` is on. This is the Receiver, and without it your iPhone cannot find the Mac on the Wi-Fi. If you had to switch it on, restart the Receiver.
- If the app says the device on this Wi-Fi is not the laptop you paired, type `voice-qr` in a terminal on your computer and scan the Pairing QR code it shows.
- **Anywhere (needs Tailscale)**, for use away from that Wi-Fi or on networks that block device-to-device traffic, needs Tailscale connected on both devices and an `https://` URL (from `tailscale serve status`) in the pairing code or settings.

### Unauthorized (`401`)
- Check that the bearer token in /voice for terminal matches the `token` value in `~/.config/voice-for-terminal/config.toml` on your computer (on Windows, `%USERPROFILE%\.config\voice-for-terminal\config.toml`). The simplest fix is to type `voice-qr` in a terminal on your computer and scan the Pairing QR code it shows.

### "This is not your paired Receiver"
- Your Receiver has shown before that it is the paired one, and this time that answer was missing or wrong. The app sent neither your bearer token nor the recording; it is under **Unsent Clips**.
- Start the Receiver on your computer ([Is the Receiver running?](#is-the-receiver-running)), then tap **Send Again**. Over Tailscale, you also see this message while the Receiver is stopped.
- If it runs, scan its Pairing QR code again. This is needed after the bearer token changed, or when you went back to an older version of the Receiver.

### The app still uses the previous computer
- Changing the URL alone keeps **Same Wi-Fi**. Saving a different token by hand removes the previous Wi-Fi address. Scan the new Receiver's pairing code to use **Same Wi-Fi** again.

### Dictation does not start while locked
- Unlock your iPhone once after a restart. The app can then read your Pairing while locked.
- Check **Dictation** in the app for the reason. A short message also appears on the Lock Screen when iOS allows it. If you have not paired yet, tap **Scan Pairing Code**.
- `iOS did not allow the microphone from the Lock Screen. Open the app and start there.` means iOS refused a start from outside the app (`cannotInterruptOthers` or `cannotStartRecording`). Open the app to start a Dictation. `Another app or a call is using the microphone. Try again afterwards.` is used for `insufficientPriority` and `isBusy` only.
- `The microphone did not start. Open the app and start there.` means that the microphone did not start from outside the app, also not on a second try, and iOS gave no reason.
- A failed microphone start also shows a small `Code: ...` under **Dictation**, for example `Code: AVAudioRecorder control-back-N0-P0-M1-F1-T2`, readable with VoiceOver. [Its parts](../ios/README.md#the-code-of-a-failed-start) say where the start came from and what the app knew. Include it when reporting the problem. It appears only inside the app, clears on the next start or a different error, and is never shown on the Lock Screen.
- Under **Device Permissions**, tap **Allow** for the microphone. If you denied access earlier, tap **Open Settings** and turn on **Microphone**. If a call or another app is using it, try again afterwards.
- Open /voice for terminal once and ensure **Microphone** shows `Allowed` and **Live Activities** shows `Enabled`.
- Open iOS **Settings -> Face ID & Passcode -> Allow Access When Locked** and enable **Control Center**, **Lock Screen Widgets**, and **Live Activities**.
- See **Setup Guide** inside the app (or [ios/README.md](../ios/README.md)) for adding the Lock Screen control, Action Button (iPhone 15 Pro and newer), round Lock Screen widget, or Control Center control. The round widget needs Face ID or your passcode first. If iOS opens the app instead, it records there at once.

### Dictation stopped or a second press did nothing
- **No speech detected** appears on the Lock Screen and under **Last Dictation** after eight seconds without speech. The app discards the Clip.
- **Interrupted, sent what was recorded** means a call, Siri, an alarm or the microphone cut the Dictation short. Check the Transcript before continuing.
- **Stopped after 5 minutes, sent what was recorded** means that the Dictation reached the 5-minute limit. Anything you said after that was not recorded. Start a new Dictation for the rest.
- **Interrupted** without a timer can mean that the app closed while recording or sending. Open it to clear the old activity. Check the computer and **Unsent Clips** before trying again.
- If iOS asks for Face ID or your passcode when you press the control again or tap **Stop** in the Live Activity, unlock to stop at once, or pause for about 10 seconds: that stops and sends without a tap.
- **Still sending the last Clip** also applies during **Send Again**. Wait for it to finish, then press again. No new Dictation is queued.

### Upload failed or timed out
- The app requests a Live Activity alert with sound and keeps the failure on the Lock Screen for up to 15 minutes, or until the last Unsent Clip is sent or discarded. iOS controls whether the alert lights the screen or makes a sound. Check **Last Dictation** for the reason (after iOS closed the app, it is next to the recording) and **Unsent Clips** for **Send Again**.
- **"Not sent"** means that the Receiver did not take the recording. If the message says **Pair again in the app**, scan a new pairing code from your computer first, then tap **Send Again**. If it says **The Clip is too large**, make a shorter Dictation.
- **"No Transcript made"** means that the Receiver got the recording but could not turn it into text. Tap **Send Again**.
- **"No answer in time"** means that the whole recording was sent but the answer did not come in time, or iOS cancelled the upload before reporting how much was sent. This happens with a long recording, a slow computer or a locked iPhone, where iOS stops the app after about 30 seconds. The text may already be on your computer. If it is not, tap **Send Again**: if the Receiver has the finished text, it pastes it at once, into the window that is in front at that moment.
- **Send Again** does not paste the same recording twice. That needs a Receiver that is up to date (run the install command again to update it) and was not restarted in between. One exception: if a paste tool pastes but then reports an error or takes longer than 5 seconds, the Receiver counts that as not pasted, and **Send Again** pastes the text a second time. When the app says "Not pasted", look at the screen of your computer before you tap **Send Again**.
- **"Not pasted"** means that the Receiver has the text but could not paste it; see [The Transcript arrives but nothing is pasted](#the-transcript-arrives-but-nothing-is-pasted). **Send Again** tries the paste again.
- **"No words recognised"** means that the Receiver heard no speech in the recording. Nothing was pasted.
- /voice for terminal never sends a recording again by itself.
- Every unsent recording is kept for up to 1 hour, across a restart of /voice for terminal, and then deleted the next time /voice for terminal runs. Starting a new dictation never replaces an earlier unsent recording.
- Once your receiver is reachable again, open /voice for terminal, click into the window you want on your computer, and tap **Send Again** (or **Discard Clip**) on each recording under **Unsent Clips**.

## The Receiver on Your Computer

The Receiver works on Windows 10/11, macOS 13+ and Wayland Linux. The commands to stop, start and check it, read its log and show the Pairing QR code again are in the README, for [Windows](../README.md#receiver-commands-on-windows), [macOS](../README.md#receiver-commands-on-macos) and [Linux](../README.md#receiver-commands-on-linux).

To show the Pairing QR code again, type `voice-qr` in a new terminal on your computer. It changes nothing, so phones that are already paired keep working. If the command is not found, run the install command again and answer `y` when it offers to add the command's folder to your PATH.

If you are not sure what is wrong, run the install command again ([Windows](../README.md#receiver-setup-windows), [macOS](../README.md#install-on-macos), [Linux](../README.md#quick-install)). It keeps your Pairing settings, repairs the install, starts the Receiver and shows the Pairing QR code. On Linux and macOS, that includes making the Receiver's Python environment anew when it is damaged. If an update there stops before it is complete, for example without internet, the installer puts the version from before back.

### Is the Receiver running?

Open this address in a browser on the computer itself: `http://127.0.0.1:8765/health`. It shows `{"ok": true}` when the Receiver is ready. It does not answer while the speech model is still loading or downloading. If it stays silent, restart the Receiver and read its log.

### The installer stops with "Timed out" or "was not ready after 300 seconds"

The first start downloads a speech model of about 0.5 GB, or 1.6 GB for an NVIDIA GPU or for Apple Silicon with macOS 14 or newer. With an NVIDIA GPU the install also downloads about 1.3 GB of CUDA libraries. On a slow connection the installer can give up while the Receiver is still downloading. Wait until the address above answers, then type `voice-qr` in a new terminal to see the Pairing QR code. If the command is not found, run the install command again.

### An upgrade on Windows was interrupted

After `Ctrl+C` or an error during an upgrade, the installer tries to start the installed Receiver again and says whether it runs. Wait for that message before you close the window. If package replacement was interrupted, the Receiver may stay stopped; the installer says so. If the window was closed or the computer lost power, the Receiver may also stay stopped. In each case, run the install command again: it finishes the upgrade and replaces half-installed packages and a private Python that no longer runs. If you press `Ctrl+C` while the installer waits for the new Receiver to be ready, the Receiver keeps running.

### The Windows installer says that the Receiver belongs to another account

Only one account on a PC can have the Receiver, so the installer changed nothing. Upgrade or uninstall it from the account it names. To use it in your own account instead, first uninstall it from that one. If that account no longer exists, or the installer could not read which account it is and nobody on the PC uses the Receiver, run the line that the installer prints in PowerShell as administrator, then run your command again.

### Firewall

- **Windows:** Windows Defender Firewall blocks your iPhone until an administrator approves the Receiver once. Run the install command again and answer `y`, then approve the one Windows prompt. The two rules cover only the Receiver's own program, on Private networks, for devices on your local network. Also set your Wi-Fi to **Private network** in Windows.
  - Do not click **Allow** in Windows' own firewall prompt without an administrator account: Windows then creates a rule that blocks the Receiver. Running the install command again and answering `y` removes that rule, with the same approval.
  - If you cannot get administrator approval for the rules, the installer still finishes, but **Same Wi-Fi** does not work yet. **Anywhere (needs Tailscale)** needs no firewall rule, but setting it up on Windows needs PowerShell as administrator once; see [Receiver Setup (Windows)](../README.md#receiver-setup-windows). Without any administrator approval, your iPhone cannot reach the computer.
- **macOS:** if macOS asks whether `python3` or `python3.12` may accept incoming connections, choose **Allow**: this is /voice for terminal, a private copy that only it uses. If you chose **Deny**, open **System Settings > Network > Firewall > Options** and allow incoming connections for the Receiver's Python.
- **Linux:** run the install command again. With `ufw` it asks before it opens TCP port 8766 for your local network; with `firewalld` it prints the commands for that port, and you run them. If your iPhone still does not find the computer with `firewalld`, also allow the name lookup: `sudo firewall-cmd --permanent --add-service=mdns`, then `sudo firewall-cmd --reload`. With another firewall, allow TCP port 8766 and UDP port 5353 (mDNS, the name lookup) from your local network yourself.

### The Transcript arrives but nothing is pasted

The app says "Not pasted", shows the text and keeps the recording under **Unsent Clips**. If you paste the text by hand, tap **Discard Clip** or leave it; it is deleted the next time /voice for terminal runs after an hour. The Transcript is usually on your clipboard, so try to paste it by hand. If it is not there, copying it failed too. The Receiver's log says why a paste failed. Then check:

- **macOS:** pasting needs the Accessibility permission. Open **System Settings > Privacy & Security > Accessibility** and switch on the Python that the installer and the log name. macOS calls it `python3` or `python3.12`. This is /voice for terminal: a private copy that only it uses. Switch it on once. If it is not in the list, click `+`, press `Cmd+Shift+G`, paste that full path and choose **Open**. macOS ties the permission to that exact Python. A normal upgrade keeps it. If an upgrade has to change it, the installer tells you: switch the old entry off and the new one on. If pasting is still blocked, restart the Receiver.
- **Windows:** the Receiver cannot press keys in a window that runs as administrator. Paste there by hand, or use a normal window. Click into the window you want before you speak.
- **Windows, classic console window:** WSL and some other programs read the paste keys themselves. Right-click in the window to paste, or use Windows Terminal.
- **Linux:** the Receiver needs a Wayland session and `omarchy-clipboard-paste-text`, or `wl-copy` with `wtype`. GNOME and KDE Plasma do not accept key presses from `wtype`, so paste by hand there. On Hyprland without Omarchy, the Receiver may not know your desktop session; see [Pasting on Linux](../README.md#pasting-on-linux).

### A Dictation is slow, or the GPU is not used

The log line `Speech engine:` names the engine, model and device chosen at the start. A later line with `CUDA failed` means the Receiver switched to the processor. With `device = "auto"`, Windows and Linux use an NVIDIA GPU if there is one, else the processor. If the GPU runs out of memory, the Receiver switches to the processor until it restarts. On Windows it also does that for any other CUDA failure; on Linux another CUDA failure is reported as an error. If you added an NVIDIA GPU or driver after installing, run the install command again. See [Graphics Card or Processor](../README.md#graphics-card-or-processor).

/voice for terminal is a personal project. Older and Intel Macs are tested only on the maintainer's own hardware, and speed there may vary. It has been tried by hand on a Windows computer and on an Intel Mac with macOS 13.

### The Start-Dictation shortcut does nothing

- Set `ntfy_topic_url` in `config.toml` first; see [Optional Laptop Nudge Trigger](../README.md#5-optional-laptop-nudge-trigger-ntfy-chime). On Windows, restart the Receiver afterwards.
- On Linux the shortcut is a keybind in your desktop's own settings. On Omarchy and Hyprland, run the install command again and answer `y` when it offers to add the keybind. If you chose Skip before, first delete the `start_dictation_shortcut` line in `config.toml`. On other desktops, or when Hyprland uses `hyprland.lua`, bind the keys to the command the installer prints.
- On Windows and macOS another program may already use the same keys. The log then says that the shortcut is not active. Choose another one in `start_dictation_shortcut` and restart the Receiver.

### Uninstall

A plain uninstall keeps your Pairing settings, so installing again needs no new Pairing. Adding `--purge` (Linux and macOS) or `-Purge` (Windows) removes them too, together with your global word list and snippets. The commands are in the README, for [Windows](../README.md#uninstall-on-windows), [macOS](../README.md#uninstall-on-macos) and [Linux](../README.md#uninstall). What stays on your computer is listed in the [Privacy Policy](privacy.md#data-stored-on-your-computer).

## Reporting a Bug or Requesting Help

Open an issue at [github.com/s10ege/voice-for-terminal/issues](https://github.com/s10ege/voice-for-terminal/issues) and include:

- Your iOS version and iPhone model
- Your computer's system and version (Windows, macOS or Linux), and whether it has an NVIDIA GPU
- The last lines of the Receiver's log. Read them first and remove anything private, such as addresses and folder names. Never post your bearer token or a Pairing QR code
- How you triggered dictation (in-app button, `voice-for-terminal://dictate` link, Lock Screen, Control Center, Action Button, or Siri)
- Any error message shown in /voice for terminal or the Live Activity

No GitHub account? Write to [voiceforterminal@icloud.com](mailto:voiceforterminal@icloud.com) with the same details.
Never send your bearer token or a Pairing QR code.

## Related Documentation

- [Project README](../README.md)
- [iOS Setup Guide](../ios/README.md)
- [Privacy Policy](privacy.md)
