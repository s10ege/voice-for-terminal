"""Tests for VoiceBridge QR pairing payload contract, Tailscale discovery, and CLI."""

from __future__ import annotations

import functools
import io
import json
from pathlib import Path
import subprocess

import pytest
import segno

from voicebridge import pair


def test_build_pairing_payload_matches_exact_contract_example() -> None:
    payload = pair.build_pairing_payload("https://laptop.example.ts.net", "abc123")
    assert payload == '{"v":1,"url":"https://laptop.example.ts.net","token":"abc123"}'


def test_build_pairing_payload_normalizes_url_and_round_trips_special_token_chars() -> None:
    token = 'tok+en/with=special&chars?and space#1 "quoted" back\\slash'
    payload = pair.build_pairing_payload("  HTTPS://laptop.example.ts.net:8443/  ", token)

    decoded = json.loads(payload)
    assert decoded == {"v": 1, "url": "https://laptop.example.ts.net:8443", "token": token}
    assert type(decoded["v"]) is int
    assert "\n" not in payload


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
def test_build_pairing_payload_rejects_invalid_or_non_https_urls(bad_url: str) -> None:
    with pytest.raises(pair.PairError):
        pair.build_pairing_payload(bad_url, "abc123")


@pytest.mark.parametrize("bad_token", ["", "   ", "abc\ndef", "abc\rdef"])
def test_build_pairing_payload_rejects_empty_or_multiline_token(bad_token: str) -> None:
    with pytest.raises(pair.PairError):
        pair.build_pairing_payload("https://laptop.example.ts.net", bad_token)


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


@pytest.mark.parametrize(
    ("serve_rc", "serve_stdout"),
    [
        (0, "No serve config\n"),
        (0, "https://laptop.example.ts.net (tailnet only)\n|-- / proxy http://127.0.0.1:8765\n"),
        (1, ""),
    ],
)
def test_discover_tailscale_https_url_fails_without_serve_route_for_configured_port(
    serve_rc: int, serve_stdout: str
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[1:] == ["serve", "status"]:
            return subprocess.CompletedProcess(cmd, serve_rc, stdout=serve_stdout, stderr="")
        payload = json.dumps({"BackendState": "Running", "Self": {"DNSName": "laptop.example.ts.net."}})
        return subprocess.CompletedProcess(cmd, 0, stdout=payload, stderr="")

    with pytest.raises(pair.PairError, match=r"tailscale serve --bg http://127\.0\.0\.1:8777"):
        pair.discover_tailscale_https_url(
            host="127.0.0.1",
            port=8777,
            which=lambda _name: "/usr/bin/tailscale",
            run=fake_run,
        )
    assert calls == [["/usr/bin/tailscale", "serve", "status"]]


def test_discover_tailscale_https_url_errors_when_tailscale_missing() -> None:
    with pytest.raises(pair.PairError, match="Tailscale CLI"):
        pair.discover_tailscale_https_url(which=lambda _name: None)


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
    assert len(encoded_payloads) == 1
    assert json.loads(encoded_payloads[0]) == {
        "v": 1,
        "url": "https://laptop.example.ts.net",
        "token": secret_token,
    }

    output = out.getvalue()
    assert '"Scan pairing code"' in output
    assert "Camera" not in output
    assert "Receiver URL: https://laptop.example.ts.net" in output
    assert "--show-token" in output
    assert any(ch in output for ch in ("▀", "▄", "█"))
    assert secret_token not in output
    assert secret_token not in err.getvalue()


def test_cli_show_token_prints_raw_token(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    secret_token = "manual-entry-token-123456"
    cfg.write_text(f'token = "{secret_token}"\n', encoding="utf-8")

    out = io.StringIO()
    err = io.StringIO()
    rc = pair.main(
        ["--config", str(cfg), "--show-token"],
        stdout=out,
        stderr=err,
        discover_url=lambda **_kw: "https://laptop.example.ts.net",
    )

    assert rc == 0, err.getvalue()
    output = out.getvalue()
    assert "Receiver URL: https://laptop.example.ts.net" in output
    assert f"Bearer token: {secret_token}" in output


def test_cli_fails_when_token_empty_or_no_serve_route(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text('token = ""\n', encoding="utf-8")

    out = io.StringIO()
    err = io.StringIO()
    rc = pair.main(
        ["--config", str(cfg)],
        stdout=out,
        stderr=err,
        discover_url=lambda **_kw: "https://laptop.example.ts.net",
    )
    assert rc == 1
    assert "Bearer token" in err.getvalue()

    cfg.write_text('token = "valid-token"\nport = 8777\n', encoding="utf-8")

    def no_route_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="No serve config\n", stderr="")

    err2 = io.StringIO()
    rc2 = pair.main(
        ["--config", str(cfg)],
        stdout=out,
        stderr=err2,
        discover_url=functools.partial(
            pair.discover_tailscale_https_url,
            which=lambda _name: "/usr/bin/tailscale",
            run=no_route_run,
        ),
    )
    assert rc2 == 1
    assert "tailscale serve --bg http://127.0.0.1:8777" in err2.getvalue()
    assert "--url" not in err2.getvalue()
    assert out.getvalue() == ""


def test_cli_rejects_url_override(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text('token = "valid-token"\n', encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        pair.main(
            ["--config", str(cfg), "--url", "https://other.example.ts.net"],
            stdout=io.StringIO(),
            stderr=io.StringIO(),
            discover_url=lambda **_kw: "https://laptop.example.ts.net",
        )
    assert exc_info.value.code == 2
