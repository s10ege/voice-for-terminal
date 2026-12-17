"""Optional laptop shortcut helper that sends a 'speak now' nudge via ntfy.

iOS does not allow a remote push to open the microphone or start recording on a
locked iPhone. This helper simply chimes the phone with a notification as a cue
to start recording. If a tap link is configured, tapping the notification opens
it, for example ``voice-for-terminal://dictate`` to open the iOS app and start dictation.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Callable
from urllib import error as urllib_error
from urllib import request as urllib_request

from voice_for_terminal.config import ConfigError, load_config


MESSAGE = "Speak now"
TAP_MESSAGE = "Speak now - tap to dictate"
TITLE = "/voice for terminal"


class NotifyError(RuntimeError):
    """Raised when publishing the ntfy nudge fails."""


def send_speak_now(
    topic_url: str,
    *,
    token: str = "",
    click_url: str = "",
    timeout: float = 5.0,
    opener: Callable[..., object] = urllib_request.urlopen,
) -> None:
    """POST a high-priority 'speak now' notification to the configured ntfy topic."""
    url = topic_url.strip()
    headers = {
        "Title": TITLE,
        "Priority": "high",
        "Tags": "microphone",
        "Content-Type": "text/plain; charset=utf-8",
    }
    if token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"

    click = click_url.strip()
    if click:
        headers["Click"] = click
        headers["Actions"] = json.dumps([{"action": "view", "label": "Record", "url": click}])

    req = urllib_request.Request(
        url,
        data=(TAP_MESSAGE if click else MESSAGE).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with opener(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status >= 400:
                raise NotifyError(f"ntfy returned HTTP {status}")
    except (urllib_error.URLError, OSError, ValueError) as exc:
        raise NotifyError(f"Failed to send ntfy notification: {exc}") from exc


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voice-for-terminal-notify",
        description="Send an optional 'speak now' push chime to your iPhone via ntfy.",
    )
    parser.add_argument("--config", help="Path to config.toml (default: ~/.config/voice-for-terminal/config.toml)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        config = load_config(config_path=args.config)
        config.validate_for_notify()
        send_speak_now(
            config.ntfy_topic_url, token=config.ntfy_token, click_url=config.ntfy_click_url
        )
    except (ConfigError, NotifyError) as exc:
        print(f"voice-for-terminal-notify: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
