"""Tests for /voice for terminal QR pairing payload contract, Tailscale discovery, and CLI."""

from __future__ import annotations

import functools
import io
import json
from pathlib import Path
import subprocess

import pytest
import segno

from voice_for_terminal import pair


def test_build_pairing_payload_matches_exact_contract_example() -> None:
    payload = pair.build_pairing_payload("https://laptop.example.ts.net", "abc123")
    assert payload == '{"v":1,"url":"https://laptop.example.ts.net","token":"abc123"}'


def test_build_pairing_payload_round_trips_special_token_chars() -> None:
    token = 'tok+en/with=special&chars?and space#1 "quoted" back\\slash\nline'
    payload = pair.build_pairing_payload("https://laptop.example.ts.net:8443", token)

    decoded = json.loads(payload)
    assert decoded == {"v": 1, "url": "https://laptop.example.ts.net:8443", "token": token}
    assert type(decoded["v"]) is int
    assert "\n" not in payload


@pytest.fixture
def serve_config() -> dict:
    return {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {
            "laptop.example.ts.net:443": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}}
            }
        },
    }


def test_extract_serve_https_url_handles_multi_route_and_avoids_port_prefix_collision() -> None:
    config = {
        "TCP": {"8443": {"HTTPS": True}, "443": {"HTTPS": True}},
        "Web": {
            "laptop.example.ts.net:8443": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:87650"}}
            },
            "laptop.example.ts.net:443": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}}
            },
        },
    }
    assert (
        pair.extract_serve_https_url(config, "http://127.0.0.1:8765")
        == "https://laptop.example.ts.net"
    )
    assert pair.extract_serve_https_url(config, "http://127.0.0.1:87650") == "https://laptop.example.ts.net:8443"
    assert pair.extract_serve_https_url(config, "http://127.0.0.1:9999") is None


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0", ""])
def test_discover_tailscale_https_url_matches_loopback_serve_route(host: str, serve_config: dict) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps(serve_config),
            stderr="",
        )

    url = pair.discover_tailscale_https_url(
        host=host,
        port=8765,
        which=lambda name: "/usr/bin/tailscale" if name == "tailscale" else None,
        run=fake_run,
    )
    assert url == "https://laptop.example.ts.net"
    assert calls == [["/usr/bin/tailscale", "serve", "status", "--json"]]


@pytest.mark.parametrize(
    ("serve_rc", "serve_stdout"),
    [
        (0, "null\n"),
        (
            0,
            '{"TCP":{"443":{"HTTPS":true}},"Web":{"laptop.example.ts.net:443":'
            '{"Handlers":{"/":{"Proxy":"http://127.0.0.1:8765"}}}}}',
        ),
        (1, ""),
    ],
)
def test_discover_tailscale_https_url_fails_without_serve_route_for_configured_port(
    serve_rc: int, serve_stdout: str
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, serve_rc, stdout=serve_stdout, stderr="")

    with pytest.raises(pair.PairError, match=r"tailscale serve --bg http://127\.0\.0\.1:8777"):
        pair.discover_tailscale_https_url(
            host="127.0.0.1",
            port=8777,
            which=lambda _name: "/usr/bin/tailscale",
            run=fake_run,
        )
    assert calls == [["/usr/bin/tailscale", "serve", "status", "--json"]]


def test_discover_tailscale_https_url_errors_when_tailscale_missing() -> None:
    with pytest.raises(pair.PairError, match="Tailscale CLI"):
        pair.discover_tailscale_https_url(host="127.0.0.1", port=8765, which=lambda _name: None)


def test_discovery_rejects_invalid_json() -> None:
    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="invalid JSON", stderr="")

    with pytest.raises(pair.PairError, match="tailscale serve status --json"):
        pair.discover_tailscale_https_url(
            host="127.0.0.1", port=8765, which=lambda _name: "/usr/bin/tailscale", run=fake_run
        )


@pytest.mark.parametrize("mount", ["/health", "/health/", "/dictate", "/dictate/"])
@pytest.mark.parametrize(
    "handler",
    [
        {"Proxy": "http://127.0.0.1:3000"},
        {"Proxy": "http://127.0.0.1:8765"},
        {"Text": "another application"},
        {"Path": "/srv/other-app"},
        {"Redirect": "https://other.example.ts.net"},
    ],
)
@pytest.mark.parametrize("show_token", [False, True])
def test_cli_refuses_endpoint_overrides_without_emitting_credentials(
    tmp_path: Path, serve_config: dict, mount: str, handler: dict, show_token: bool
) -> None:
    serve_config["Web"]["laptop.example.ts.net:443"]["Handlers"][mount] = handler
    cfg = tmp_path / "config.toml"
    cfg.write_text('token = "secret-bearer-token"\n', encoding="utf-8")

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(serve_config), stderr="")

    out = io.StringIO()
    err = io.StringIO()
    rc = pair.main(
        ["--config", str(cfg), *(["--show-token"] if show_token else [])],
        stdout=out,
        stderr=err,
        discover_url=functools.partial(
            pair.discover_tailscale_https_url,
            which=lambda _name: "/usr/bin/tailscale",
            run=fake_run,
        ),
    )

    assert rc == 1
    assert out.getvalue() == ""
    assert "Could not determine" in err.getvalue()
    assert "secret-bearer-token" not in err.getvalue()


@pytest.mark.parametrize(
    "proxy",
    [
        "http://127.0.0.1:8765/app",
        "http://127.0.0.1:8765/",
        "http://127.0.0.1:8765?query=1",
        "https://127.0.0.1:8765",
        "http://127.0.0.1:87650",
    ],
)
def test_discovery_rejects_other_upstream_paths_or_destinations(serve_config: dict, proxy: str) -> None:
    serve_config["Web"]["laptop.example.ts.net:443"]["Handlers"]["/"]["Proxy"] = proxy
    assert pair.extract_serve_https_url(serve_config, "http://127.0.0.1:8765") is None


@pytest.mark.parametrize("mount", ["/app", "/health", "/dictate"])
def test_discovery_rejects_receiver_mounted_below_root(serve_config: dict, mount: str) -> None:
    handlers = serve_config["Web"]["laptop.example.ts.net:443"]["Handlers"]
    handlers[mount] = handlers.pop("/")
    assert pair.extract_serve_https_url(serve_config, "http://127.0.0.1:8765") is None


@pytest.mark.parametrize("listener", [{"HTTP": True}, {"TCPForward": "127.0.0.1:8765"}, {}])
def test_discovery_requires_an_https_listener(serve_config: dict, listener: dict) -> None:
    serve_config["TCP"]["443"] = listener
    assert pair.extract_serve_https_url(serve_config, "http://127.0.0.1:8765") is None


def test_discovery_does_not_associate_an_http_target_with_another_https_origin(serve_config: dict) -> None:
    serve_config["Web"]["laptop.example.ts.net:443"]["Handlers"]["/"]["Proxy"] = "http://127.0.0.1:3000"
    serve_config["TCP"]["80"] = {"HTTP": True}
    serve_config["Web"]["laptop.example.ts.net:80"] = {
        "Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}}
    }
    assert pair.extract_serve_https_url(serve_config, "http://127.0.0.1:8765") is None


@pytest.mark.parametrize("foreground_matches", [False, True])
def test_discovery_uses_foreground_web_configuration(serve_config: dict, foreground_matches: bool) -> None:
    background_target = "http://127.0.0.1:3000" if foreground_matches else "http://127.0.0.1:8765"
    foreground_target = "http://127.0.0.1:8765" if foreground_matches else "http://127.0.0.1:3000"
    serve_config["Web"]["laptop.example.ts.net:443"]["Handlers"]["/"]["Proxy"] = background_target
    serve_config["Foreground"] = {
        "session": {
            "TCP": {"443": {"HTTPS": True}},
            "Web": {
                "laptop.example.ts.net:443": {"Handlers": {"/": {"Proxy": foreground_target}}}
            },
        }
    }
    expected = "https://laptop.example.ts.net" if foreground_matches else None
    assert pair.extract_serve_https_url(serve_config, "http://127.0.0.1:8765") == expected


def test_discovery_uses_foreground_listener_configuration(serve_config: dict) -> None:
    serve_config["Foreground"] = {"session": {"TCP": {"443": {"HTTP": True}}}}
    assert pair.extract_serve_https_url(serve_config, "http://127.0.0.1:8765") is None


@pytest.mark.parametrize(
    "mount", ["/other", "/healthcheck", "/dictate-other", "/health/other", "/dictate/other"]
)
def test_discovery_preserves_unrelated_routes(serve_config: dict, mount: str) -> None:
    serve_config["Web"]["laptop.example.ts.net:443"]["Handlers"][mount] = {"Proxy": "http://127.0.0.1:3000"}
    assert pair.extract_serve_https_url(serve_config, "http://127.0.0.1:8765") == "https://laptop.example.ts.net"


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
        return subprocess.CompletedProcess(cmd, 0, stdout="null\n", stderr="")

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
