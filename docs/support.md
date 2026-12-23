# /voice for terminal Support

/voice for terminal is an open-source iOS client for dictating to your own self-hosted /voice for terminal laptop receiver. It also includes an in-app **Offline Mic Test** that works without any server.

## Getting the App

Install /voice for terminal from TestFlight now, for early testing. The App Store comes next, for the public launch. The invite link is in [Get the App](../README.md#get-the-app).

## Testing Without a Server

1. Open **/voice for terminal** on your iPhone. If the setup flow opens, tap **Skip**.
2. Under **Offline Mic Test**, tap **Start Mic Test** and allow Microphone access when prompted.
3. Speak and pause for about 10 seconds (or tap **Stop Mic Test**) to verify live level metering, silence auto-stop, and local playback.

## Common Setup & Troubleshooting

### Connection test fails (`Test Connection`)
- Confirm the laptop receiver (`voice-for-terminal-server`) is running and reachable at `GET /health`.
- **Same Wi-Fi** (default, nothing extra to install): confirm your iPhone and laptop are on the same Wi-Fi. Guest and public Wi-Fi often block device-to-device traffic, and a sleeping laptop does not answer.
- Open iOS **Settings -> Apps -> /voice for terminal** and make sure **Local Network** is on.
- If you use a firewall on a Linux laptop, re-run the installer (or `python -m voice_for_terminal.firewall`) so the Wi-Fi port is open for your local network. On a Mac, allow incoming connections for the Receiver's Python in **System Settings > Network > Firewall > Options**. On Windows, see [Receiver Setup (Windows)](../README.md#receiver-setup-windows) for the firewall rules, and set the Wi-Fi to **Private network**.
- If the app says the device on this Wi-Fi is not the laptop you paired, scan a fresh pairing code with `voice-for-terminal-pair`.
- **Anywhere (needs Tailscale)**, for use away from that Wi-Fi or on networks that block device-to-device traffic, needs Tailscale connected on both devices and an `https://` URL (from `tailscale serve status`) in the pairing code or settings.

### Unauthorized (`401`)
- Check that the bearer token in /voice for terminal matches the `token` value in `~/.config/voice-for-terminal/config.toml` on your laptop.

### Dictation does not start while locked
- Open /voice for terminal once and ensure **Microphone** shows `Allowed` and **Live Activities** shows `Enabled`.
- Open iOS **Settings -> Face ID & Passcode -> Allow Access When Locked** and enable **Control Center**, **Lock Screen Widgets**, and **Live Activities**.
- See **Setup Guide** inside the app (or [ios/README.md](../ios/README.md)) for adding the Lock Screen control, Control Center control, or Action Button (iPhone 15 Pro and newer).

### Upload failed or timed out
- /voice for terminal never auto-resends a failed recording so text is not pasted twice.
- Every unsent recording is kept for up to 1 hour, across a restart of /voice for terminal, and then deleted the next time /voice for terminal runs. Starting a new dictation never replaces an earlier unsent recording.
- Once your receiver is reachable again, open /voice for terminal and tap **Send Again** (or **Discard Clip**) on each recording under **Unsent Clips**.

## Reporting a Bug or Requesting Help

Open an issue at [github.com/s10ege/voice-for-terminal/issues](https://github.com/s10ege/voice-for-terminal/issues) and include:

- Your iOS version and iPhone model
- How you triggered dictation (in-app button, `voice-for-terminal://dictate` link, Lock Screen, Control Center, Action Button, or Siri)
- Any error message shown in /voice for terminal or the Live Activity

## Related Documentation

- [Project README](../README.md)
- [iOS Setup Guide](../ios/README.md)
- [Privacy Policy](privacy.md)
