"""Terminal QR code pairing helper for /voice for terminal."""

from __future__ import annotations

import argparse
import io
import json
import shutil
import subprocess
import sys
from typing import Callable, TextIO

import segno

from voice_for_terminal.config import ConfigError, load_config


class PairError(RuntimeError):
    """Raised when pairing configuration or Tailscale HTTPS URL cannot be resolved."""


def build_pairing_payload(base_url: str, token: str) -> str:
    """Build the shared /voice for terminal QR pairing payload.

    Contract (compact JSON text, scanned by the app's in-app "Scan pairing code" scanner):
      {"v":1,"url":"https://<laptop>.<tailnet>.ts.net","token":"<bearer token>"}
    """
    return json.dumps({"v": 1, "url": base_url, "token": token}, separators=(",", ":"))


def format_local_target(host: str, port: int) -> str:
    """Format the local receiver URL that `tailscale serve --bg` fronts."""
    if host in {"", "0.0.0.0"}:
        host = "127.0.0.1"
    return f"http://{host}:{port}"


def extract_serve_https_url(serve_config: dict, target_url: str) -> str | None:
    """Find an HTTPS origin routing receiver requests unchanged to `target_url`."""
    listeners = {}
    web_servers = {}
    for scope in [serve_config, *serve_config.get("Foreground", {}).values()]:
        listeners.update(scope.get("TCP", {}))
        web_servers.update(scope.get("Web", {}))

    for host_port, web in web_servers.items():
        host, _, port = host_port.rpartition(":")
        if not listeners.get(port, {}).get("HTTPS"):
            continue
        handlers = web.get("Handlers", {})
        if handlers.get("/", {}).get("Proxy") != target_url:
            continue
        if any(path in handlers for path in ("/health", "/health/", "/dictate", "/dictate/")):
            continue
        suffix = "" if port == "443" else f":{port}"
        return f"https://{host}{suffix}"
    return None


def discover_tailscale_https_url(
    *,
    host: str,
    port: int,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    """Discover this laptop's Tailscale HTTPS base URL for the receiver."""
    tailscale_bin = which("tailscale")
    if not tailscale_bin:
        raise PairError("Tailscale CLI was not found on PATH. Install Tailscale and sign in.")

    target_url = format_local_target(host, port)

    try:
        serve_proc = run(
            [tailscale_bin, "serve", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if serve_proc.returncode == 0:
            matched = extract_serve_https_url(json.loads(serve_proc.stdout) or {}, target_url)
            if matched:
                return matched
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise PairError(f"Failed to read `tailscale serve status --json`: {exc}") from exc

    raise PairError(
        "Could not determine this laptop's Tailscale HTTPS URL. "
        f"Ensure Tailscale is signed in and running (`tailscale serve --bg {target_url}`)."
    )


def render_terminal_qr(payload: str) -> str:
    """Render a compact Unicode terminal QR code for `payload`."""
    qr = segno.make(payload, error="m")
    buf = io.StringIO()
    qr.terminal(out=buf, compact=True)
    return buf.getvalue()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voice-for-terminal-pair",
        description=(
            "Display a /voice for terminal pairing QR code in the terminal. "
            'Scan it from the /voice for terminal iPhone app with "Scan pairing code".'
        ),
    )
    parser.add_argument(
        "--config",
        help="Path to config.toml (default: ~/.config/voice-for-terminal/config.toml)",
    )
    parser.add_argument(
        "--show-token",
        action="store_true",
        help="Also print the raw bearer token in plain text for manual entry.",
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    discover_url: Callable[..., str] = discover_tailscale_https_url,
) -> int:
    args = _build_parser().parse_args(argv)
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr

    try:
        config = load_config(config_path=args.config)
        config.validate_for_server()
        base_url = discover_url(host=config.host, port=config.port)
        pairing_payload = build_pairing_payload(base_url, config.token)
        qr_text = render_terminal_qr(pairing_payload)
    except (ConfigError, PairError) as exc:
        print(f"Error: {exc}", file=err)
        return 1

    print(
        'To pair, open /voice for terminal on your iPhone, tap "Scan pairing code", scan this QR code, and confirm:',
        file=out,
    )
    print(file=out)
    print(qr_text, end="", file=out)
    print(f"Receiver URL: {base_url}", file=out)
    if args.show_token:
        print(f"Bearer token: {config.token}", file=out)
    else:
        print(
            "Bearer token: (hidden; run 'voice-for-terminal-pair --show-token' for manual entry)",
            file=out,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
