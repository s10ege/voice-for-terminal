"""Tests for the /voice for terminal QR pairing payload (v2) contract, Tailscale discovery, and CLI."""

from __future__ import annotations

import functools
import io
import json
from pathlib import Path
import subprocess

import pytest
import segno
from test_lan_server import https_request, running_lan_server, trusting
from test_server import running_server

from voice_for_terminal import pair, tls
from voice_for_terminal.config import load_config


EXAMPLES = json.loads(
    (Path(__file__).resolve().parents[2] / "docs" / "pairing-payload-examples.json").read_text(
        encoding="utf-8"
    )
)
BUILDABLE_EXAMPLES = [example for example in EXAMPLES["valid"] if "build" in example]


@pytest.mark.parametrize("example", BUILDABLE_EXAMPLES, ids=lambda example: example["name"])
def test_build_pairing_payload_matches_shared_examples(example: dict) -> None:
    assert pair.build_pairing_payload(**example["build"]) == example["code"]


def test_build_pairing_payload_round_trips_special_token_chars() -> None:
    token = 'tok+en/with=special&chars?and space#1 "quoted" back\\slash\nline'
    payload = pair.build_pairing_payload(
        host="vft-1a2b3c4d.local", port=8766, fingerprint="ab" * 32, token=token
    )

    decoded = json.loads(payload)
    assert decoded == {
        "v": 2,
        "host": "vft-1a2b3c4d.local",
        "port": 8766,
        "fp": "ab" * 32,
        "token": token,
    }
    assert type(decoded["v"]) is int
    assert "\n" not in payload


def write_config(tmp_path: Path, token: str = "secret-bearer-token", extra: str = "") -> Path:
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'token = "{token}"\n{extra}', encoding="utf-8")
    return cfg


@pytest.fixture
def identity(tmp_path: Path) -> tls.TlsIdentity:
    return tls.ensure_identity(tmp_path / "tls")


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


def test_discovery_uses_the_macos_app_cli_when_tailscale_is_not_on_path(serve_config: dict) -> None:
    app_cli = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert cmd[0] == app_cli
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(serve_config), stderr="")

    url = pair.discover_tailscale_https_url(
        host="127.0.0.1", port=8765, which=lambda name: name if name == app_cli else None, run=fake_run
    )

    assert url == "https://laptop.example.ts.net"


def test_discovery_rejects_invalid_json() -> None:
    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="invalid JSON", stderr="")

    with pytest.raises(pair.PairError, match="tailscale serve status --json"):
        pair.discover_tailscale_https_url(
            host="127.0.0.1", port=8765, which=lambda _name: "/usr/bin/tailscale", run=fake_run
        )


@pytest.mark.parametrize("mount", ["/health", "/health/", "/dictate", "/dictate/"])
def test_cli_omits_tailscale_when_an_endpoint_is_overridden(
    tmp_path: Path, identity: tls.TlsIdentity, serve_config: dict, mount: str
) -> None:
    serve_config["Web"]["laptop.example.ts.net:443"]["Handlers"][mount] = {"Text": "another application"}
    cfg = write_config(tmp_path)

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(serve_config), stderr="")

    out = io.StringIO()
    rc = pair.main(
        ["--config", str(cfg)],
        stdout=out,
        stderr=io.StringIO(),
        discover_url=functools.partial(
            pair.discover_tailscale_https_url,
            which=lambda _name: "/usr/bin/tailscale",
            run=fake_run,
        ),
    )

    assert rc == 0
    assert "laptop.example.ts.net" not in out.getvalue()
    assert "Tailscale: not set up" in out.getvalue()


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


def test_cli_prints_qr_and_urls_without_raw_token_by_default(
    tmp_path: Path, identity: tls.TlsIdentity, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_token = "super-secret-bearer-token-9f8e7d6c"
    cfg = write_config(tmp_path, secret_token, 'host = "127.0.0.1"\nport = 8765\nlan_port = 8777\n')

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
        "v": 2,
        "host": identity.hostname,
        "port": 8777,
        "fp": identity.fingerprint,
        "token": secret_token,
        "ts": "https://laptop.example.ts.net",
    }

    output = out.getvalue()
    assert '"Scan pairing code"' in output
    assert "same Wi-Fi" in output
    assert "Camera" not in output
    assert f"Receiver on this Wi-Fi: https://{identity.hostname}:8777" in output
    assert f"(SHA-256): {identity.fingerprint}" in output
    assert "Receiver over Tailscale (for use away from this Wi-Fi): https://laptop.example.ts.net" in output
    assert "--show-token" in output
    assert any(ch in output for ch in ("▀", "▄", "█"))
    assert secret_token not in output
    assert secret_token not in err.getvalue()


def test_cli_without_tailscale_pairs_over_the_local_network_only(
    tmp_path: Path, identity: tls.TlsIdentity, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = write_config(tmp_path)
    encoded_payloads: list[str] = []
    real_make = segno.make
    monkeypatch.setattr(
        pair.segno,
        "make",
        lambda content, *a, **kw: encoded_payloads.append(content) or real_make(content, *a, **kw),
    )

    def tailscale_missing(**_kw: object) -> str:
        raise pair.PairError("Tailscale CLI was not found on PATH.")

    out = io.StringIO()
    rc = pair.main(["--config", str(cfg)], stdout=out, stderr=io.StringIO(), discover_url=tailscale_missing)

    assert rc == 0
    assert "ts" not in json.loads(encoded_payloads[0])
    assert "Tailscale: not set up (optional" in out.getvalue()


def test_cli_show_token_prints_raw_token(tmp_path: Path, identity: tls.TlsIdentity) -> None:
    secret_token = "manual-entry-token-123456"
    cfg = write_config(tmp_path, secret_token)

    out = io.StringIO()
    err = io.StringIO()
    rc = pair.main(
        ["--config", str(cfg), "--show-token"],
        stdout=out,
        stderr=err,
        discover_url=lambda **_kw: "https://laptop.example.ts.net",
    )

    assert rc == 0, err.getvalue()
    assert f"Bearer token: {secret_token}" in out.getvalue()


def test_cli_fails_without_token_or_certificate(tmp_path: Path) -> None:
    out = io.StringIO()
    err = io.StringIO()

    rc = pair.main(
        ["--config", str(write_config(tmp_path, token=""))],
        stdout=out,
        stderr=err,
        discover_url=lambda **_kw: "https://laptop.example.ts.net",
    )
    assert rc == 1
    assert "Bearer token" in err.getvalue()

    err = io.StringIO()
    rc = pair.main(
        ["--config", str(write_config(tmp_path, token="valid-token"))],
        stdout=out,
        stderr=err,
        discover_url=lambda **_kw: "https://laptop.example.ts.net",
    )
    assert rc == 1
    assert "No receiver certificate" in err.getvalue()
    assert out.getvalue() == ""


def test_cli_with_a_network_host_says_how_to_fix_the_config(
    tmp_path: Path, identity: tls.TlsIdentity
) -> None:
    cfg = tmp_path / "vft.toml"
    cfg.write_text('token = "secret-bearer-token"\nhost = "0.0.0.0"\n', encoding="utf-8")
    out = io.StringIO()
    err = io.StringIO()

    rc = pair.main(
        ["--config", str(cfg)],
        stdout=out,
        stderr=err,
        discover_url=lambda **_kw: "https://laptop.example.ts.net",
    )

    assert rc == 1
    assert f'Set `host = "127.0.0.1"` in {cfg}' in err.getvalue()
    assert "lan_port" in err.getvalue()
    assert out.getvalue() == ""


def test_cli_rejects_url_override(tmp_path: Path) -> None:
    cfg = write_config(tmp_path, token="valid-token")

    with pytest.raises(SystemExit) as exc_info:
        pair.main(
            ["--config", str(cfg), "--url", "https://other.example.ts.net"],
            stdout=io.StringIO(),
            stderr=io.StringIO(),
            discover_url=lambda **_kw: "https://laptop.example.ts.net",
        )
    assert exc_info.value.code == 2


def test_showing_the_code_again_keeps_a_paired_phone_working(
    tmp_path: Path, identity: tls.TlsIdentity, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = write_config(tmp_path)
    files = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    codes: list[str] = []
    real_make = segno.make
    monkeypatch.setattr(
        pair.segno, "make", lambda content, *a, **kw: codes.append(content) or real_make(content, *a, **kw)
    )

    for options in ([], [], ["--show-token"]):
        assert pair.main(["--config", str(cfg), *options], stdout=io.StringIO(), stderr=io.StringIO()) == 0

    assert len(codes) == 3 and len(set(codes)) == 1
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == files
    # The phone paired with the first code, and the Receiver starts with the files as they are now.
    phone = json.loads(codes[0])
    receiver = tls.load_identity(tmp_path / "tls")
    assert receiver is not None and receiver.fingerprint == phone["fp"]
    with running_lan_server(receiver, token=load_config(cfg).token) as server:
        status, _ = https_request(
            server, trusting(identity), phone["host"], "POST", "/dictate", body=b"audio",
            headers={"Content-Type": "audio/mp4", "Authorization": f"Bearer {phone['token']}"},
        )
    assert status == 200


@pytest.mark.parametrize("running", [True, False])
def test_cli_shows_the_code_and_says_what_to_do_when_the_receiver_is_not_running(
    tmp_path: Path, identity: tls.TlsIdentity, monkeypatch: pytest.MonkeyPatch, running: bool
) -> None:
    # The Receiver is on this computer, so a proxy is never asked for it.
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    out = io.StringIO()
    with running_server() as (addr, _stub, _pasted):
        port = addr[1]
        if running:
            rc = pair.main(["--config", str(write_config(tmp_path, extra=f"port = {port}\n"))], stdout=out)
    if not running:
        rc = pair.main(["--config", str(write_config(tmp_path, extra=f"port = {port}\n"))], stdout=out)

    assert rc == 0
    assert "\u2588" in out.getvalue()
    assert ("The Receiver is not running" in out.getvalue()) is not running
    assert ("run the install command again" in out.getvalue()) is not running
