"""Terminal QR code pairing helper for VoiceBridge."""

from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import subprocess
import sys
from typing import Callable, TextIO
from urllib.parse import quote, urlsplit

import segno

from voicebridge.config import ConfigError, load_config


_HTTPS_URL_RE = re.compile(r"(https://\S+)")


class PairError(RuntimeError):
    """Raised when pairing configuration or Tailscale HTTPS URL cannot be resolved."""


def normalize_https_base_url(raw_url: str) -> str:
    """Validate and normalize an HTTPS receiver base URL for QR pairing."""
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned:
        raise PairError("Receiver base URL must not be empty.")

    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() != "https":
        raise PairError(
            f"Pairing URL must use https:// (got: {raw_url!r}). "
            "Expose the receiver with `tailscale serve --bg http://127.0.0.1:8765`."
        )
    if not parsed.hostname:
        raise PairError(f"Pairing URL is missing a hostname: {raw_url!r}")
    if parsed.username is not None or parsed.password is not None:
        raise PairError("Pairing URL must not include embedded credentials.")
    if parsed.query or parsed.fragment:
        raise PairError("Pairing base URL must not include a query string or fragment.")

    path = parsed.path.rstrip("/")
    return f"https://{parsed.netloc}{path}"


def build_pairing_uri(base_url: str, token: str) -> str:
    """Build the shared VoiceBridge QR pairing URI.

    Contract:
      voicebridge://pair?url=<percent-encoded https base URL>&token=<percent-encoded bearer token>
    """
    normalized_url = normalize_https_base_url(base_url)
    if not token.strip():
        raise PairError("Bearer token is empty. Set `token` in ~/.config/voicebridge/config.toml.")
    if "\r" in token or "\n" in token:
        raise PairError("Bearer token must not contain newline characters.")

    encoded_url = quote(normalized_url, safe="")
    encoded_token = quote(token, safe="")
    return f"voicebridge://pair?url={encoded_url}&token={encoded_token}"


def _format_local_target(host: str, port: int) -> str:
    local_host = host.strip()
    if not local_host or local_host in {"0.0.0.0", "::"}:
        local_host = "127.0.0.1"
    if ":" in local_host:
        return f"http://[{local_host}]:{port}"
    return f"http://{local_host}:{port}"


def _line_matches_target(line: str, target_url: str) -> bool:
    padded = f" {line} "
    return f" {target_url} " in padded or f" {target_url}/" in padded


def extract_serve_https_url(serve_status_text: str, target_url: str) -> str | None:
    """Extract the Tailscale Serve https:// URL fronting `target_url`."""
    current_url: str | None = None
    for line in serve_status_text.splitlines():
        match = _HTTPS_URL_RE.search(line)
        if match:
            current_url = match.group(1).rstrip("/")
        if current_url and _line_matches_target(line, target_url):
            return current_url
    return None


def extract_status_json_https_url(status_json_text: str) -> str | None:
    """Extract https://<Self.DNSName> from `tailscale status --json` when Running."""
    try:
        data = json.loads(status_json_text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("BackendState") != "Running":
        return None
    self_info = data.get("Self")
    if not isinstance(self_info, dict):
        return None
    dns_name = str(self_info.get("DNSName") or "").strip().rstrip(".")
    if not dns_name:
        return None
    return f"https://{dns_name}"


def discover_tailscale_https_url(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    """Discover this laptop's Tailscale HTTPS base URL for the receiver."""
    tailscale_bin = which("tailscale")
    if not tailscale_bin:
        raise PairError(
            "Tailscale CLI was not found on PATH. Install Tailscale or pass --url https://<laptop>.<tailnet>.ts.net."
        )

    target_url = _format_local_target(host, port)

    try:
        serve_proc = run(
            [tailscale_bin, "serve", "status"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PairError(f"Failed to run `tailscale serve status`: {exc}") from exc

    if serve_proc.returncode == 0:
        matched = extract_serve_https_url(serve_proc.stdout, target_url)
        if matched:
            return normalize_https_base_url(matched)

    try:
        status_proc = run(
            [tailscale_bin, "status", "--json"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PairError(f"Failed to run `tailscale status --json`: {exc}") from exc

    if status_proc.returncode == 0:
        dns_url = extract_status_json_https_url(status_proc.stdout)
        if dns_url:
            return normalize_https_base_url(dns_url)

    raise PairError(
        "Could not determine this laptop's Tailscale HTTPS URL. "
        f"Ensure Tailscale is signed in and running (`tailscale serve --bg {target_url}`), "
        "or pass --url https://<laptop>.<tailnet>.ts.net."
    )


def render_terminal_qr(payload: str) -> str:
    """Render a compact Unicode terminal QR code for `payload`."""
    qr = segno.make(payload, error="m")
    buf = io.StringIO()
    qr.terminal(out=buf, compact=True)
    return buf.getvalue()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voicebridge-pair",
        description="Display a VoiceBridge pairing QR code in the terminal for the iPhone Camera app.",
    )
    parser.add_argument(
        "--config",
        help="Path to config.toml (default: ~/.config/voicebridge/config.toml)",
    )
    parser.add_argument(
        "--url",
        help="Override receiver HTTPS base URL (default: auto-detected from Tailscale)",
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
        base_url = (
            normalize_https_base_url(args.url)
            if args.url
            else discover_url(host=config.host, port=config.port)
        )
        pairing_uri = build_pairing_uri(base_url, config.token)
        qr_text = render_terminal_qr(pairing_uri)
    except (ConfigError, PairError) as exc:
        print(f"Error: {exc}", file=err)
        return 1

    print("Scan this QR code with your iPhone Camera app to pair VoiceBridge:", file=out)
    print(file=out)
    print(qr_text, end="", file=out)
    if not qr_text.endswith("\n"):
        print(file=out)
    print(f"Receiver URL: {base_url}", file=out)
    if args.show_token:
        print(f"Bearer token: {config.token}", file=out)
    else:
        print(
            "Bearer token: (hidden; run 'voicebridge-pair --show-token' for manual entry)",
            file=out,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
