"""Tests for the HTTPS receiver that phones on the same network connect to."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import http.client
import json
import logging
from pathlib import Path
import signal
import socket
import ssl
import threading
import time

import pytest

from voice_for_terminal import server as server_module, tls
from voice_for_terminal.config import Config
from voice_for_terminal.server import VoiceForTerminalServer, create_lan_server


class StubTranscriber:
    def transcribe(self, audio_bytes: bytes, *, language: str | None = None) -> str:
        return "merhaba Claude Code"


@pytest.fixture
def identity(tmp_path: Path) -> tls.TlsIdentity:
    return tls.ensure_identity(tmp_path / "tls")


@contextmanager
def running_lan_server(identity: tls.TlsIdentity, token: str = "lan-secret") -> Iterator[VoiceForTerminalServer]:
    config = Config(token=token, lan_port=0, paste_enabled=False)
    server = create_lan_server(config, identity, transcriber=StubTranscriber())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def trusting(identity: tls.TlsIdentity) -> ssl.SSLContext:
    return ssl.create_default_context(cafile=str(identity.cert_path))


def https_request(
    server: VoiceForTerminalServer,
    trust: ssl.SSLContext,
    server_name: str,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, object]]:
    raw = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5)
    conn = http.client.HTTPConnection("127.0.0.1")
    conn.sock = trust.wrap_socket(raw, server_hostname=server_name)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, json.loads(response.read().decode("utf-8"))
    finally:
        conn.close()


def test_lan_server_listens_on_every_interface_over_tls(identity: tls.TlsIdentity) -> None:
    with running_lan_server(identity) as server:
        assert server.server_address[0] == "0.0.0.0"
        assert server.ssl_context is not None


def test_health_is_served_over_https_to_a_client_that_trusts_the_certificate(
    identity: tls.TlsIdentity,
) -> None:
    with running_lan_server(identity) as server:
        status, payload = https_request(server, trusting(identity), identity.hostname, "GET", "/health")

    assert (status, payload) == (200, {"ok": True})


def test_dictate_still_requires_the_bearer_token_over_https(identity: tls.TlsIdentity) -> None:
    with running_lan_server(identity, token="lan-secret") as server:
        trust = trusting(identity)
        status, _ = https_request(
            server, trust, identity.hostname, "POST", "/dictate", body=b"audio",
            headers={"Content-Type": "audio/mp4"},
        )
        assert status == 401

        status, _ = https_request(
            server, trust, identity.hostname, "POST", "/dictate", body=b"audio",
            headers={"Content-Type": "audio/mp4", "Authorization": "Bearer wrong"},
        )
        assert status == 401

        status, payload = https_request(
            server, trust, identity.hostname, "POST", "/dictate", body=b"audio",
            headers={"Content-Type": "audio/mp4", "Authorization": "Bearer lan-secret"},
        )
        assert (status, payload) == (200, {"text": "merhaba Claude Code"})


def test_rejection_reaches_a_client_that_is_still_uploading_over_https(
    identity: tls.TlsIdentity,
) -> None:
    # Larger than the socket buffers, so the upload only completes if the server keeps reading.
    body = b"x" * (16 * 1024 * 1024)
    with running_lan_server(identity) as server:
        status, payload = https_request(
            server, trusting(identity), identity.hostname, "POST", "/dictate", body=body,
            headers={"Content-Type": "audio/mp4", "Authorization": "Bearer wrong"},
        )

    assert status == 401
    assert "error" in payload


def test_a_client_pinned_to_a_different_certificate_is_rejected(
    identity: tls.TlsIdentity, tmp_path: Path
) -> None:
    other = tls.ensure_identity(tmp_path / "other")
    with running_lan_server(identity) as server:
        with pytest.raises(ssl.SSLCertVerificationError):
            https_request(server, trusting(other), identity.hostname, "GET", "/health")


def test_plain_http_to_the_https_port_gets_no_answer(identity: tls.TlsIdentity) -> None:
    with running_lan_server(identity) as server:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            with pytest.raises((http.client.HTTPException, ConnectionError, OSError)):
                conn.request("GET", "/health")
                conn.getresponse().read()
        finally:
            conn.close()


def test_a_stalled_client_does_not_block_other_clients(identity: tls.TlsIdentity) -> None:
    with running_lan_server(identity) as server:
        stalled = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5)
        try:
            status, payload = https_request(
                server, trusting(identity), identity.hostname, "GET", "/health"
            )
        finally:
            stalled.close()

    assert (status, payload) == (200, {"ok": True})


@contextmanager
def capped_lan_server(
    identity: tls.TlsIdentity, max_connections: int, request_header_timeout: float | None = None
) -> Iterator[VoiceForTerminalServer]:
    extra = {} if request_header_timeout is None else {"request_header_timeout": request_header_timeout}
    server = VoiceForTerminalServer(
        ("127.0.0.1", 0),
        token="lan-secret",
        transcriber=StubTranscriber(),
        paste_enabled=False,
        ssl_context=tls.server_ssl_context(identity),
        max_connections=max_connections,
        **extra,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_connections_past_the_cap_are_closed_without_starting_more_threads(
    identity: tls.TlsIdentity, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=server_module.__name__)
    with capped_lan_server(identity, max_connections=2) as server:
        port = server.server_address[1]
        threads_before = set(threading.enumerate())
        held = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(2)]
        excess: list[socket.socket] = []
        try:
            for _ in range(5):
                extra = socket.create_connection(("127.0.0.1", port), timeout=5)
                excess.append(extra)
                try:
                    assert extra.recv(1) == b""
                except ConnectionError:
                    pass
                assert f"Connection from {extra.getsockname()} dropped" in caplog.text
            assert len(set(threading.enumerate()) - threads_before) == 2
        finally:
            for sock in held + excess:
                sock.close()


def test_health_and_dictate_succeed_while_other_connections_are_open_up_to_the_cap(
    identity: tls.TlsIdentity,
) -> None:
    with capped_lan_server(identity, max_connections=3) as server:
        port = server.server_address[1]
        held = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(2)]
        try:
            raw = socket.create_connection(("127.0.0.1", port), timeout=5)
            conn = http.client.HTTPConnection("127.0.0.1")
            conn.sock = trusting(identity).wrap_socket(raw, server_hostname=identity.hostname)
            try:
                conn.request("GET", "/health")
                response = conn.getresponse()
                assert (response.status, json.loads(response.read())) == (200, {"ok": True})

                conn.request(
                    "POST", "/dictate", body=b"audio",
                    headers={"Content-Type": "audio/mp4", "Authorization": "Bearer lan-secret"},
                )
                response = conn.getresponse()
                assert (response.status, json.loads(response.read())) == (
                    200, {"text": "merhaba Claude Code"},
                )
            finally:
                conn.close()
        finally:
            for sock in held:
                sock.close()


def test_slots_are_released_when_connections_close(identity: tls.TlsIdentity) -> None:
    with capped_lan_server(identity, max_connections=1) as server:
        port = server.server_address[1]
        trust = trusting(identity)
        held = socket.create_connection(("127.0.0.1", port), timeout=5)
        held.close()
        deadline = time.monotonic() + 10
        while True:
            try:
                status, payload = https_request(server, trust, identity.hostname, "GET", "/health")
                break
            except (OSError, http.client.HTTPException):
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        assert (status, payload) == (200, {"ok": True})


def test_an_idle_connection_after_the_handshake_is_dropped(
    identity: tls.TlsIdentity, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server_module, "LAN_IDLE_TIMEOUT", 0.2)
    with running_lan_server(identity) as server:
        raw = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5)
        idle = trusting(identity).wrap_socket(raw, server_hostname=identity.hostname)
        try:
            try:
                received = idle.recv(1)
            except (ssl.SSLError, ConnectionError):
                received = b""
        finally:
            idle.close()

    assert received == b""


def _secure_socket(identity: tls.TlsIdentity, server: VoiceForTerminalServer) -> ssl.SSLSocket:
    raw = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5)
    return trusting(identity).wrap_socket(raw, server_hostname=identity.hostname)


def _closed_by_server(sock: socket.socket) -> bool:
    try:
        return sock.recv(1) == b""
    except (ssl.SSLError, ConnectionError):
        return True


def _wait_for_health(server: VoiceForTerminalServer, identity: tls.TlsIdentity) -> None:
    deadline = time.monotonic() + 10
    while True:
        try:
            status, payload = https_request(
                server, trusting(identity), identity.hostname, "GET", "/health"
            )
            break
        except (OSError, http.client.HTTPException):
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)
    assert (status, payload) == (200, {"ok": True})


def test_a_connection_that_never_starts_the_handshake_is_closed_and_its_slot_released(
    identity: tls.TlsIdentity,
) -> None:
    with capped_lan_server(identity, max_connections=1, request_header_timeout=0.3) as server:
        silent = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5)
        try:
            assert _closed_by_server(silent)
        finally:
            silent.close()
        _wait_for_health(server, identity)


def test_a_connection_that_completes_the_handshake_but_sends_no_request_is_closed(
    identity: tls.TlsIdentity,
) -> None:
    with capped_lan_server(identity, max_connections=1, request_header_timeout=0.3) as server:
        secure = _secure_socket(identity, server)
        try:
            assert _closed_by_server(secure)
        finally:
            secure.close()
        _wait_for_health(server, identity)


def test_a_connection_that_sends_its_request_headers_too_slowly_is_closed(
    identity: tls.TlsIdentity,
) -> None:
    with capped_lan_server(identity, max_connections=1, request_header_timeout=0.4) as server:
        secure = _secure_socket(identity, server)
        try:
            closed = False
            for byte in b"GET /health HTTP/1.1\r\nHost: x\r\nX-Slow: " + b"a" * 100:
                try:
                    secure.sendall(bytes([byte]))
                except (ssl.SSLError, OSError):
                    closed = True
                    break
                time.sleep(0.05)
            assert closed or _closed_by_server(secure)
        finally:
            secure.close()
        _wait_for_health(server, identity)


def test_a_slow_upload_that_keeps_sending_is_not_cut_off(identity: tls.TlsIdentity) -> None:
    with capped_lan_server(identity, max_connections=1, request_header_timeout=0.4) as server:
        secure = _secure_socket(identity, server)
        try:
            secure.sendall(
                b"POST /dictate HTTP/1.1\r\nHost: x\r\nContent-Type: audio/mp4\r\n"
                b"Authorization: Bearer lan-secret\r\nContent-Length: 10\r\n\r\n"
            )
            for _ in range(10):
                time.sleep(0.1)
                secure.sendall(b"a")
            response = b""
            while b"merhaba Claude Code" not in response:
                chunk = secure.recv(4096)
                if not chunk:
                    break
                response += chunk
        finally:
            secure.close()

    assert response.startswith(b"HTTP/1.1 200")
    assert b"merhaba Claude Code" in response


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_main_serves_plain_http_on_localhost_and_https_with_announcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:


    port, lan_port = _free_port(), _free_port()
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        f'token = "main-secret"\nport = {port}\nlan_port = {lan_port}\npaste_enabled = false\n',
        encoding="utf-8",
    )
    announced: list[str] = []

    class FakeAdvertiser:
        def __init__(self, identity: tls.TlsIdentity, announced_port: int) -> None:
            self.identity = identity
            self.port = announced_port

        def start(self) -> None:
            announced.append(f"start {self.identity.hostname}:{self.port}")

        def stop(self) -> None:
            announced.append("stop")

    monkeypatch.setattr(server_module, "LanAdvertiser", FakeAdvertiser)
    monkeypatch.setattr(server_module, "load_transcriber", lambda _config: (_LoadableStub(), None))
    results: dict[str, object] = {}
    original_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

    def probe_then_stop() -> None:
        identity = tls.load_identity(tmp_path / "tls")
        for _ in range(100):
            try:
                plain = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                plain.request("GET", "/health")
                results["plain"] = plain.getresponse().status
                raw = socket.create_connection(("127.0.0.1", lan_port), timeout=2)
                secure = http.client.HTTPConnection("127.0.0.1")
                secure.sock = trusting(identity).wrap_socket(raw, server_hostname=identity.hostname)
                secure.request("GET", "/health")
                results["lan"] = secure.getresponse().status
                break
            except (OSError, AttributeError):
                threading.Event().wait(0.1)
                identity = tls.load_identity(tmp_path / "tls")
        if signal.getsignal(signal.SIGTERM) is not original_handlers[signal.SIGTERM]:
            signal.raise_signal(signal.SIGTERM)

    prober = threading.Thread(target=probe_then_stop, daemon=True)
    prober.start()
    try:
        assert server_module.main(["--config", str(config_file)]) == 0
    finally:
        prober.join(timeout=5)
        for sig, handler in original_handlers.items():
            signal.signal(sig, handler)

    assert results == {"plain": 200, "lan": 200}
    assert announced[0].startswith("start vft-") and announced[0].endswith(f":{lan_port}")
    assert announced[-1] == "stop"


class _LoadableStub(StubTranscriber):
    def load(self) -> None:
        pass
