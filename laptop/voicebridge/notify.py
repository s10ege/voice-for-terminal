"""Optional laptop shortcut helper that sends a 'speak now' nudge via ntfy.

iOS does not allow a remote push to open the microphone or start recording on a
locked iPhone. This helper simply chimes the phone with a notification so the
user can press the Action Button or Lock Screen control.
"""

from __future__ import annotations

import argparse
import sys
from typing import Callable
from urllib import error as urllib_error
from urllib import request as urllib_request

from voicebridge.config import ConfigError, load_config


DEFAULT_MESSAGE = "Speak now - press Action Button on your iPhone"
DEFAULT_TITLE = "VoiceBridge"


class NotifyError(RuntimeError):
    """Raised when publishing the ntfy nudge fails."""


def send_speak_now(
    topic_url: str,
    *,
    token: str = "",
    title: str = DEFAULT_TITLE,
    message: str = DEFAULT_MESSAGE,
    timeout: float = 5.0,
    opener: Callable[..., object] = urllib_request.urlopen,
) -> None:
    """POST a high-priority 'speak now' notification to the configured ntfy topic."""
    url = topic_url.strip()
    if not (url.startswith("https://") or url.startswith("http://")):
        raise NotifyError(f"Invalid ntfy topic URL: {url!r}")

    headers = {
        "Title": title,
        "Priority": "high",
        "Tags": "microphone",
        "Content-Type": "text/plain; charset=utf-8",
    }
    if token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"

    req = urllib_request.Request(
        url,
        data=message.encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with opener(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status >= 400:
                raise NotifyError(f"ntfy returned HTTP {status}")
    except (urllib_error.URLError, OSError) as exc:
        raise NotifyError(f"Failed to send ntfy notification: {exc}") from exc


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voicebridge-notify",
        description="Send an optional 'speak now' push chime to your iPhone via ntfy.",
    )
    parser.add_argument("--config", help="Path to config.toml (default: ~/.config/voicebridge/config.toml)")
    parser.add_argument("--message", default=DEFAULT_MESSAGE, help="Notification body text")
    parser.add_argument("--title", default=DEFAULT_TITLE, help="Notification title")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        config = load_config(config_path=args.config)
        config.validate_for_notify()
        send_speak_now(
            config.ntfy_topic_url,
            token=config.ntfy_token,
            title=args.title,
            message=args.message,
        )
    except (ConfigError, NotifyError) as exc:
        print(f"voicebridge-notify: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
