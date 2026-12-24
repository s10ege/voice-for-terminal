"""Terminal QR code pairing helper for /voice for terminal."""

from __future__ import annotations

import argparse
import http.client
import io
import json
import shutil
import subprocess
import sys
from typing import Callable, TextIO

import segno

from voice_for_terminal.config import ConfigError, load_config
from voice_for_terminal.tls import load_identity

TAILSCALE_APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


class PairError(RuntimeError):
    """Raised when pairing configuration or the Tailscale HTTPS URL cannot be resolved."""


def build_pairing_payload(
    *,
    host: str,
    port: int,
    fingerprint: str,
    token: str,
    tailscale_url: str | None = None,
) -> str:
    """Build the shared /voice for terminal QR pairing payload (version 2).

    Contract (compact JSON text, scanned by the app's in-app "Scan pairing code" scanner):
      {"v":2,"host":"vft-1a2b3c4d.local","port":8766,"fp":"<sha256 hex>","token":"<bearer token>"}
    with an optional "ts":"https://<laptop>.<tailnet>.ts.net" when Tailscale serve is set up.
    """
    payload: dict[str, object] = {
        "v": 2,
        "host": host,
        "port": port,
        "fp": fingerprint,
        "token": token,
    }
    if tailscale_url:
        payload["ts"] = tailscale_url
    return json.dumps(payload, separators=(",", ":"))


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
    tailscale_bin = which("tailscale") or which(TAILSCALE_APP_CLI)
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


def receiver_is_running(host: str, port: int) -> bool:
    """Whether the Receiver on this computer answers. http.client never asks a proxy for it."""
    conn = http.client.HTTPConnection(host, port, timeout=2)
    try:
        conn.request("GET", "/health")
        return conn.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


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
        identity = load_identity(config.tls_dir)
        if identity is None:
            raise PairError(
                f"No receiver certificate found in {config.tls_dir}. "
                "Re-run the installer, or start the receiver once to create it."
            )
        try:
            tailscale_url: str | None = discover_url(host=config.host, port=config.port)
        except PairError:
            tailscale_url = None
        pairing_payload = build_pairing_payload(
            host=identity.hostname,
            port=config.lan_port,
            fingerprint=identity.fingerprint,
            token=config.token,
            tailscale_url=tailscale_url,
        )
        qr_text = render_terminal_qr(pairing_payload)
    except (ConfigError, PairError) as exc:
        print(f"Error: {exc}", file=err)
        return 1

    print(
        'To pair, connect your iPhone to the same Wi-Fi as this computer, open /voice for terminal, '
        'tap "Scan pairing code", scan this QR code, and confirm:',
        file=out,
    )
    print(file=out)
    print(qr_text, end="", file=out)
    print(f"Receiver on this Wi-Fi: https://{identity.hostname}:{config.lan_port}", file=out)
    print(f"Certificate fingerprint (SHA-256): {identity.fingerprint}", file=out)
    if tailscale_url:
        print(f"Receiver over Tailscale (for use away from this Wi-Fi): {tailscale_url}", file=out)
    else:
        print(
            "Tailscale: not set up (optional, only needed away from this Wi-Fi or on networks "
            "that block devices from reaching each other).",
            file=out,
        )
    if args.show_token:
        print(f"Bearer token: {config.token}", file=out)
    else:
        print(
            "Bearer token: (hidden; add --show-token to show it)",
            file=out,
        )
    if not receiver_is_running(config.host, config.port):
        print(
            "\nThe Receiver is not running, so your iPhone cannot connect yet. If this computer has just "
            "started, wait a minute. Otherwise run the install command again: it starts the Receiver and "
            "keeps your pairing. You find it at https://github.com/s10ege/voice-for-terminal",
            file=out,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
