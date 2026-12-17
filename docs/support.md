# /voice for terminal Support

/voice for terminal is an open-source iOS client for dictating to your own self-hosted /voice for terminal laptop receiver. It also includes an in-app **Offline Mic Test** that works without any server.

## Testing Without a Server

1. Open **/voice for terminal** on your iPhone.
2. Under **Offline Mic Test**, tap **Start Mic Test** and allow Microphone access when prompted.
3. Speak and pause for about 10 seconds (or tap **Stop Mic Test**) to verify live level metering, silence auto-stop, and local playback.

## Common Setup & Troubleshooting

### Connection test fails (`Test Connection`)
- Confirm the laptop receiver (`voice-for-terminal-server`) is running and reachable at `GET /health`.
- Confirm you entered an `https://` URL (for example from `tailscale serve status`) with no typos.
- Confirm both your iPhone and laptop are connected to the same Tailscale tailnet.

### Unauthorized (`401`)
- Check that the bearer token in /voice for terminal matches the `token` value in `~/.config/voice-for-terminal/config.toml` on your laptop.

### Dictation does not start while locked
- Open /voice for terminal once and ensure **Microphone** shows `Allowed` and **Live Activities** shows `Enabled`.
- Open iOS **Settings -> Face ID & Passcode -> Allow Access When Locked** and enable **Control Center**, **Lock Screen Widgets**, and **Live Activities**.
- See **Setup Guide** inside the app (or [ios/README.md](../ios/README.md)) for adding the Lock Screen control, Control Center control, or Action Button (iPhone 15 Pro and newer).

### Upload failed or timed out
- /voice for terminal never auto-resends a failed recording so text is not pasted twice.
- Once your receiver is reachable again, open /voice for terminal and tap **Retry Upload** (or **Discard Recording**) under **Unsent Recording**.

## Reporting a Bug or Requesting Help

Open an issue at [github.com/s10ege/voice-for-terminal/issues](https://github.com/s10ege/voice-for-terminal/issues) and include:

- Your iOS version and iPhone model
- How you triggered dictation (in-app button, `voice-for-terminal://dictate` link, Lock Screen, Control Center, Action Button, or Siri)
- Any error message shown in /voice for terminal or the Live Activity

## Related Documentation

- [Project README](../README.md)
- [iOS Setup Guide](../ios/README.md)
- [Privacy Policy](privacy.md)
