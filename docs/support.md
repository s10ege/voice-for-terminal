# VoiceBridge Support

VoiceBridge is an open-source iOS client for dictating to your own self-hosted VoiceBridge laptop receiver. It also includes an in-app **Offline Mic Test** that works without any server.

## Testing Without a Server

1. Open **VoiceBridge** on your iPhone.
2. Under **Offline Mic Test**, tap **Start Mic Test** and allow Microphone access when prompted.
3. Speak and pause for about 2 seconds (or tap **Stop Mic Test**) to verify live level metering, silence auto-stop, and local playback.

## Common Setup & Troubleshooting

### Connection test fails (`Test Connection`)
- Confirm the laptop receiver (`voicebridge-server`) is running and reachable at `GET /health`.
- Confirm you entered an `https://` URL (for example from `tailscale serve status`) with no typos.
- Confirm both your iPhone and laptop are connected to the same Tailscale tailnet.

### Unauthorized (`401`)
- Check that the bearer token in VoiceBridge matches the `token` value in `~/.config/voicebridge/config.toml` on your laptop.

### Dictation does not start while locked
- Open VoiceBridge once and ensure **Microphone** shows `Allowed` and **Live Activities** shows `Enabled`.
- Open iOS **Settings -> Face ID & Passcode -> Allow Access When Locked** and enable **Control Center**, **Lock Screen Widgets**, and **Live Activities**.
- See **Setup Guide** inside the app (or [ios/README.md](../ios/README.md)) for adding the Lock Screen control, Control Center control, or Action Button (iPhone 15 Pro and newer).
- Back Tap via Apple Shortcuts is an optional path to try; it has not been verified on a device yet, so use the Lock Screen or Control Center control if it does not start dictation.

### Upload failed or timed out
- VoiceBridge never auto-resends a failed recording so text is not pasted twice.
- Once your receiver is reachable again, open VoiceBridge and tap **Retry Upload** (or **Discard Recording**) under **Unsent Recording**.

## Reporting a Bug or Requesting Help

Open an issue at [github.com/s10ege/voicebridge/issues](https://github.com/s10ege/voicebridge/issues) and include:

- Your iOS version and iPhone model
- How you triggered dictation (in-app button, Lock Screen, Control Center, Action Button, or Back Tap)
- Any error message shown in VoiceBridge or the Live Activity

## Related Documentation

- [Project README](../README.md)
- [iOS Shortcut Guide](ios-shortcut.md)
- [iOS Setup Guide](../ios/README.md)
- [Privacy Policy](privacy.md)
