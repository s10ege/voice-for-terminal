"""Tests for VoiceBridge QR pairing URI contract, Tailscale discovery, and CLI."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
from urllib.parse import parse_qs, urlsplit

import pytest
import segno

from voicebridge import pair


def test_build_pairing_uri_matches_exact_contract_example() -> None:
    uri = pair.build_pairing_uri("https://laptop.example.ts.net", "abc123")
    assert uri == "voicebridge://pair?url=https%3A%2F%2Flaptop.example.ts.net&token=abc123"


def test_build_pairing_uri_normalizes_url_and_percent_encodes_special_token_chars() -> None:
    token = "tok+en/with=special&chars?and space#1"
    uri = pair.build_pairing_uri("  HTTPS://laptop.example.ts.net:8443/  ", token)

    assert uri.startswith("voicebridge://pair?url=https%3A%2F%2Flaptop.example.ts.net%3A8443&token=")
    # Spaces must be percent-encoded as %20, never '+' (matches Swift URLComponents).
    assert "%20" in uri
    assert "+" not in uri.split("token=", 1)[1]

    parsed = urlsplit(uri)
    assert parsed.scheme == "voicebridge"
    assert parsed.netloc == "pair"
    params = parse_qs(parsed.query, strict_parsing=True)
    assert params == {
        "url": ["https://laptop.example.ts.net:8443"],
        "token": [token],
    }


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "http://laptop.example.ts.net",
        "http://localhost:8765",
        "ftp://laptop.example.ts.net",
        "https://",
        "https://user:pass@laptop.example.ts.net",
        "https://laptop.example.ts.net?foo=bar",
        "https://laptop.example.ts.net#frag",
    ],
)
def test_build_pairing_uri_rejects_invalid_or_non_https_urls(bad_url: str) -> None:
    with pytest.raises(pair.PairError):
        pair.build_pairing_uri(bad_url, "abc123")


@pytest.mark.parametrize("bad_token", ["", "   ", "abc\ndef", "abc\rdef"])
def test_build_pairing_uri_rejects_empty_or_multiline_token(bad_token: str) -> None:
    with pytest.raises(pair.PairError):
        pair.build_pairing_uri("https://laptop.example.ts.net", bad_token)


def test_extract_serve_https_url_handles_multi_route_and_avoids_port_prefix_collision() -> None:
    serve_status = "\n".join(
        [
            "https://laptop.example.ts.net:8443 (tailnet only)",
            "|-- / proxy http://127.0.0.1:87650",
            "",
            "https://laptop.example.ts.net/ (tailnet only)",
            "|-- / proxy http://127.0.0.1:8765",
        ]
    )
    assert (
        pair.extract_serve_https_url(serve_status, "http://127.0.0.1:8765")
        == "https://laptop.example.ts.net"
    )
    assert pair.extract_serve_https_url(serve_status, "http://127.0.0.1:9999") is None


def test_discover_tailscale_https_url_prefers_serve_status() -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout="https://my-laptop.example.ts.net (tailnet only)\n|-- / proxy http://127.0.0.1:8765\n",
            stderr="",
        )

    url = pair.discover_tailscale_https_url(
        host="127.0.0.1",
        port=8765,
        which=lambda name: "/usr/bin/tailscale" if name == "tailscale" else None,
        run=fake_run,
    )
    assert url == "https://my-laptop.example.ts.net"
    assert calls == [["/usr/bin/tailscale", "serve", "status"]]


def test_discover_tailscale_https_url_falls_back_to_status_json() -> None:
    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "serve":
            return subprocess.CompletedProcess(cmd, 0, stdout="No serve config\n", stderr="")
        payload = json.dumps(
            {
                "BackendState": "Running",
                "Self": {"DNSName": "fallback-laptop.example.ts.net."},
            }
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=payload, stderr="")

    url = pair.discover_tailscale_https_url(
        which=lambda name: "/usr/bin/tailscale" if name == "tailscale" else None,
        run=fake_run,
    )
    assert url == "https://fallback-laptop.example.ts.net"


def test_discover_tailscale_https_url_errors_when_not_running_or_missing() -> None:
    with pytest.raises(pair.PairError, match="Tailscale CLI"):
        pair.discover_tailscale_https_url(which=lambda _name: None)

    def stopped_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "serve":
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="stopped")
        payload = json.dumps({"BackendState": "NeedsLogin", "Self": {"DNSName": "x.ts.net."}})
        return subprocess.CompletedProcess(cmd, 0, stdout=payload, stderr="")

    with pytest.raises(pair.PairError, match="Could not determine"):
        pair.discover_tailscale_https_url(
            which=lambda _name: "/usr/bin/tailscale",
            run=stopped_run,
        )


def test_cli_prints_qr_and_url_without_raw_token_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "config.toml"
    secret_token = "super-secret-bearer-token-9f8e7d6c"
    cfg.write_text(f'token = "{secret_token}"\nhost = "127.0.0.1"\nport = 8765\n', encoding="utf-8")

    encoded_payloads: list[str] = []
    real_make = segno.make

    def spy_make(content: str, *args: object, **kwargs: object) -> segno.QRCode:
        encoded_payloads.append(content)
        return real_make(content, *args, **kwargs)

    monkeypatch.setattr(pair.segno, "make", spy_make)

    out = io.StringIO()
    err = io.StringIO()
    rc = pair.main(
        ["--config", str(cfg)],
        stdout=out,
        stderr=err,
        discover_url=lambda **_kw: "https://laptop.example.ts.net",
    )

    assert rc == 0, err.getvalue()
    assert encoded_payloads == [
        f"voicebridge://pair?url=https%3A%2F%2Flaptop.example.ts.net&token={secret_token}"
    ]

    output = out.getvalue()
    assert "Receiver URL: https://laptop.example.ts.net" in output
    assert "--show-token" in output
    assert any(ch in output for ch in ("▀", "▄", "█"))
    assert secret_token not in output
    assert "voicebridge://pair" not in output
    assert secret_token not in err.getvalue()


def test_cli_show_token_prints_raw_token(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    secret_token = "manual-entry-token-123456"
    cfg.write_text(f'token = "{secret_token}"\n', encoding="utf-8")

    out = io.StringIO()
    err = io.StringIO()
    rc = pair.main(
        ["--config", str(cfg), "--url", "https://laptop.example.ts.net", "--show-token"],
        stdout=out,
        stderr=err,
    )

    assert rc == 0, err.getvalue()
    output = out.getvalue()
    assert "Receiver URL: https://laptop.example.ts.net" in output
    assert f"Bearer token: {secret_token}" in output


def test_cli_fails_when_token_empty_or_url_invalid(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text('token = ""\n', encoding="utf-8")

    out = io.StringIO()
    err = io.StringIO()
    rc = pair.main(["--config", str(cfg), "--url", "https://laptop.example.ts.net"], stdout=out, stderr=err)
    assert rc == 1
    assert "Bearer token" in err.getvalue()

    cfg.write_text('token = "valid-token"\n', encoding="utf-8")
    err2 = io.StringIO()
    rc2 = pair.main(["--config", str(cfg), "--url", "http://laptop.example.ts.net"], stdout=out, stderr=err2)
    assert rc2 == 1
    assert "https://" in err2.getvalue()
