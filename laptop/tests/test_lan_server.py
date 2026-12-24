"""Tests for the HTTPS receiver that phones on the same network connect to."""

from __future__ import annotations

from collections.abc import Iterator
import contextlib
from contextlib import contextmanager
import http.client
import json
import logging
from pathlib import Path
import signal
import socket
import ssl
import sys
import threading
import time

import pytest
from test_server import CHALLENGE, _expected_answer, wait_for_health
from tornado.iostream import IOStream

from voice_for_terminal import server as server_module, tls
from voice_for_terminal.config import Config
from voice_for_terminal.server import CHALLENGE_HEADER, LANGUAGE_HEADER, VoiceForTerminalServer, create_lan_server
from voice_for_terminal.transcribe import TranscriptionError


class StubTranscriber:
    def __init__(self) -> None:
        self.received: list[bytes] = []

    def transcribe(self, audio_bytes: bytes, *, language: str | None = None) -> str:
        self.received.append(audio_bytes)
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


def test_health_answers_a_challenge_over_https(identity: tls.TlsIdentity) -> None:
    with running_lan_server(identity) as server:
        status, payload = https_request(
            server, trusting(identity), identity.hostname, "GET", "/health",
            headers={CHALLENGE_HEADER: CHALLENGE, "Host": f"{identity.hostname}:8766"},
        )

    assert (status, payload["answer"]) == (200, _expected_answer("lan-secret", CHALLENGE, identity.hostname))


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


@pytest.mark.parametrize("secure", [False, True], ids=["http", "https"])
@pytest.mark.parametrize("case,status", [("token", 401), ("language", 400), ("duplicate", 400),
                                         ("size", 413), ("route", 404), ("chunked", 400)])
def test_rejection_reaches_a_client_that_is_still_uploading(
    identity: tls.TlsIdentity, secure: bool, case: str, status: int,
) -> None:
    body = b"x" * (16 * 1024 * 1024)  # Larger than the socket buffers.
    with capped_lan_server(identity, max_connections=1, secure=secure) as server:
        server.max_body_bytes = 1024
        pasted: list[str] = []
        server.paste_enabled = True
        server.paster = lambda text, *, before_paste: before_paste() or pasted.append(text) or "stub"
        conn = http.client.HTTPConnection(Config().host, server.server_address[1], timeout=5)
        if secure:
            conn.sock = _socket(identity, server)
        try:
            conn.putrequest("POST", "/missing" if case == "route" else "/dictate")
            conn.putheader("Authorization", "Bearer wrong" if case == "token" else "Bearer lan-secret")
            if case in ("language", "duplicate"):
                conn.putheader(LANGUAGE_HEADER, "yue" if case == "language" else "tr")
            if case == "duplicate":
                conn.putheader(LANGUAGE_HEADER, "en")
            conn.putheader("Transfer-Encoding" if case == "chunked" else "Content-Length",
                           "chunked" if case == "chunked" else str(len(body)))
            conn.endheaders()
            conn.send((f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n") if case == "chunked" else body)
            # A second reader keeps the client from closing first, so EOF can only come from the server.
            with conn.sock.makefile("rb") as after_reply:
                response = conn.getresponse()
                assert response.status == status
                assert "error" in json.loads(response.read())
                assert after_reply.read(1) == b""  # Times out before the 10 s header timeout.
            assert server.transcriber.received == pasted == []
        finally:
            conn.close()
        _wait_for_health(server, identity if secure else None)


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
    identity: tls.TlsIdentity, max_connections: int, request_header_timeout: float = 10,
    *, secure: bool = True, body_idle_timeout: float = 60, connection_timeout: float = 90,
    transcriber: StubTranscriber | None = None,
) -> Iterator[VoiceForTerminalServer]:
    server = VoiceForTerminalServer(
        ("127.0.0.1", 0), token="lan-secret", transcriber=transcriber or StubTranscriber(), paste_enabled=False,
        ssl_context=tls.server_ssl_context(identity) if secure else None,
        max_connections=max_connections, request_header_timeout=request_header_timeout,
        body_idle_timeout=body_idle_timeout, connection_timeout=connection_timeout,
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
                assert "Connection dropped: too many open connections" in caplog.text
            # Windows may start one shared Tornado selector thread, never one per connection.
            assert len(set(threading.enumerate()) - threads_before) <= int(sys.platform == "win32")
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
        socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5).close()
        _wait_for_health(server, identity)


@pytest.mark.parametrize("secure", [False, True], ids=["http", "https"])
def test_a_stalled_upload_is_closed_and_its_slot_released(identity: tls.TlsIdentity, secure: bool) -> None:
    with capped_lan_server(identity, max_connections=1, secure=secure, body_idle_timeout=0.2) as server:
        with _socket(identity, server, secure) as conn:
            conn.sendall(b"POST /dictate HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer lan-secret\r\n"
                         b"Content-Length: 10\r\n\r\naaaaa")
            assert _closed_by_server(conn)
        assert server.transcriber.received == []
        _wait_for_health(server, identity if secure else None)


@pytest.mark.parametrize("secure", [False, True], ids=["http", "https"])
@pytest.mark.parametrize("head", [
    b"POST /dictate HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer wrong\r\nTransfer-Encoding: chunked\r\n\r\n",
    b"PUT /health HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n",
    b"POST x HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n",
], ids=["refused-post", "non-post", "target-without-slash"])
def test_refused_and_non_post_trickle_is_closed_at_deadline_and_releases_slot(
    identity: tls.TlsIdentity, secure: bool, head: bytes,
) -> None:
    with capped_lan_server(identity, max_connections=1, secure=secure, body_idle_timeout=0.2) as server:
        with _socket(identity, server, secure) as conn:
            conn.sendall(head)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                try:
                    conn.sendall(b"1\r\na\r\n")
                except (ssl.SSLError, OSError):
                    break
                time.sleep(0.05)
            else:
                pytest.fail("trickled body stayed open past deadline")
        assert server.transcriber.received == []
        _wait_for_health(server, identity if secure else None)


def test_unsupported_method_on_keep_alive_does_not_leak_idle_timer(identity: tls.TlsIdentity) -> None:
    with capped_lan_server(identity, max_connections=1, secure=False, request_header_timeout=5, body_idle_timeout=0.15) as server:
        conn = http.client.HTTPConnection(*server.server_address, timeout=2)
        try:
            conn.request("HEAD", "/health")
            resp = conn.getresponse()
            assert resp.status == 405 and resp.read() == b""
            time.sleep(0.25)
            conn.request("GET", "/health")
            resp = conn.getresponse()
            assert (resp.status, json.loads(resp.read())) == (200, {"ok": True})
        finally:
            conn.close()


def _socket(identity: tls.TlsIdentity, server: VoiceForTerminalServer, secure: bool = True) -> socket.socket:
    raw = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5)
    return trusting(identity).wrap_socket(raw, server_hostname=identity.hostname) if secure else raw


def _closed_by_server(sock: socket.socket) -> bool:
    try:
        return sock.recv(1) == b""
    except (ssl.SSLError, ConnectionError):
        return True


def _wait_for_health(server: VoiceForTerminalServer, identity: tls.TlsIdentity | None = None) -> None:
    req = (lambda: https_request(server, trusting(identity), identity.hostname, "GET", "/health")) if identity else None
    wait_for_health(server.server_address, request=req)


@pytest.mark.parametrize("secure,request_stage", [(True, "handshake"), (True, "request"),
                                                  (True, "headers"), (False, "request"), (False, "headers")])
def test_unfinished_connections_are_closed_and_their_slots_released(
    identity: tls.TlsIdentity, secure: bool, request_stage: str,
) -> None:
    with capped_lan_server(identity, max_connections=1, secure=secure, request_header_timeout=0.3) as server:
        with _socket(identity, server, secure and request_stage != "handshake") as conn:
            if request_stage == "headers":
                for byte in b"GET /health HTTP/1.1\r\nHost: x\r\nX-Slow: " + b"a" * 20:
                    try:
                        conn.sendall(bytes([byte]))
                    except (ssl.SSLError, OSError):
                        break
                    time.sleep(0.05)
            assert _closed_by_server(conn)
        _wait_for_health(server, identity if secure else None)


def test_a_slow_upload_that_keeps_sending_is_not_cut_off(identity: tls.TlsIdentity) -> None:
    with capped_lan_server(identity, max_connections=1, request_header_timeout=0.4, body_idle_timeout=0.4) as server:
        with _socket(identity, server) as secure:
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

    assert response.startswith(b"HTTP/1.1 200")
    assert b"merhaba Claude Code" in response


def _time_first_close(server: VoiceForTerminalServer) -> list[float]:
    """Receive the seconds from accepting the first connection to the Receiver closing it."""
    seconds: list[float] = []
    start_deadline = server.start_deadline

    def start(stream: IOStream) -> None:
        server.start_deadline = start_deadline  # Only the first connection is timed.
        accepted, close = time.monotonic(), stream.close

        def timed_close(*args: object, **kwargs: object) -> None:
            if not stream.closed():
                seconds.append(time.monotonic() - accepted)
            close(*args, **kwargs)

        stream.close = timed_close
        start_deadline(stream)

    server.start_deadline = start
    return seconds


@pytest.mark.parametrize("secure", [False, True], ids=["http", "https"])
def test_a_connection_whose_replies_are_not_read_is_closed_and_its_slot_released(
    identity: tls.TlsIdentity, secure: bool,
) -> None:
    with capped_lan_server(identity, max_connections=1, secure=secure, connection_timeout=1) as server:
        closed_after = _time_first_close(server)
        with _socket(identity, server, secure) as conn:
            conn.settimeout(3)
            # Send until the Receiver closes, or until the unread replies leave no room for more.
            with pytest.raises(OSError):
                while True:
                    conn.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n" * 200)
            # Nothing is read yet, and the only slot has to come free.
            _wait_for_health(server, identity if secure else None)
            # Timed in the Receiver: when a peer that reads nothing hears of the close is up to its system.
            assert closed_after and closed_after[0] < 3, closed_after
            # Once the client reads, the end has to reach it.
            conn.settimeout(30)
            with contextlib.suppress(ssl.SSLError, ConnectionError):
                while conn.recv(65536):
                    pass


@pytest.mark.parametrize("secure", [False, True], ids=["http", "https"])
def test_a_connection_that_only_repeats_health_is_closed_and_its_slot_released(
    identity: tls.TlsIdentity, secure: bool,
) -> None:
    with capped_lan_server(identity, max_connections=1, secure=secure, connection_timeout=2) as server:
        conn = http.client.HTTPConnection("127.0.0.1")
        started = time.monotonic()
        conn.sock = _socket(identity, server, secure)
        conn.auto_open = 0
        try:
            with pytest.raises((http.client.HTTPException, OSError)):
                while time.monotonic() - started < 8:
                    conn.request("GET", "/health")
                    assert json.loads(conn.getresponse().read()) == {"ok": True}
                    time.sleep(0.05)
            assert time.monotonic() - started >= 1.9
        finally:
            conn.close()
        _wait_for_health(server, identity if secure else None)


@pytest.mark.parametrize("secure", [False, True], ids=["http", "https"])
def test_a_slow_dictation_after_a_health_check_outlives_the_connection_deadline(identity: tls.TlsIdentity, secure: bool) -> None:
    class SlowTranscriber(StubTranscriber):
        def transcribe(self, audio_bytes: bytes, *, language: str | None = None) -> str:
            time.sleep(2.2)
            return super().transcribe(audio_bytes)

    with capped_lan_server(identity, max_connections=1, secure=secure, connection_timeout=2,
                           transcriber=SlowTranscriber()) as server:
        conn = http.client.HTTPConnection("127.0.0.1")
        conn.sock = _socket(identity, server, secure)
        conn.auto_open = 0  # Every request has to use this one connection.
        try:
            conn.request("GET", "/health")
            assert json.loads(conn.getresponse().read()) == {"ok": True}
            conn.putrequest("POST", "/dictate")
            conn.putheader("Authorization", "Bearer lan-secret")
            conn.putheader("Content-Length", "6")
            conn.endheaders()
            for _ in range(6):
                time.sleep(0.4)
                conn.send(b"a")
            response = conn.getresponse()
            assert (response.status, json.loads(response.read())) == (200, {"text": "merhaba Claude Code"})
            conn.request("GET", "/health")
            assert json.loads(conn.getresponse().read()) == {"ok": True}
        finally:
            conn.close()
        assert server.transcriber.received == [b"aaaaaa"]


def test_deadlines_end_with_their_connections(identity: tls.TlsIdentity) -> None:
    with capped_lan_server(identity, max_connections=8) as server:
        for _ in range(5):
            _wait_for_health(server, identity)
        deadline = time.monotonic() + 5
        while server._deadlines and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server._deadlines == {}


@pytest.fixture
def client_addresses(monkeypatch: pytest.MonkeyPatch) -> dict[int, str]:
    """Client port -> the address the Receiver sees, because tests can only connect from this computer."""
    addresses: dict[int, str] = {}
    handle_stream = server_module._CappedHTTPServer.handle_stream
    monkeypatch.setattr(
        server_module._CappedHTTPServer, "handle_stream",
        lambda self, stream, address: handle_stream(self, stream, (addresses.get(address[1], address[0]), address[1])),
    )
    return addresses


@pytest.mark.parametrize("secure", [False, True], ids=["http", "https"])
def test_one_address_leaves_connections_for_others(
    identity: tls.TlsIdentity, secure: bool, client_addresses: dict[int, str],
) -> None:
    def connect(address: str | None) -> socket.socket:
        raw = socket.socket()
        raw.settimeout(5)
        raw.bind(("127.0.0.1", 0))
        if address:
            client_addresses[raw.getsockname()[1]] = address
        raw.connect(("127.0.0.1", server.server_address[1]))
        return raw

    def answers_health(raw: socket.socket) -> bool:
        conn = http.client.HTTPConnection("127.0.0.1")
        try:
            conn.sock = trusting(identity).wrap_socket(raw, server_hostname=identity.hostname) if secure else raw
            opened.append(conn.sock)  # Still open after this check.
            conn.request("GET", "/health")
            return conn.getresponse().status == 200
        except (http.client.HTTPException, OSError):
            return False

    opened: list[socket.socket] = []
    with capped_lan_server(identity, max_connections=32, secure=secure) as server:
        try:
            for _ in range(15):
                opened.append(connect("192.0.2.10"))
            assert answers_health(connect("192.0.2.10"))
            assert not answers_health(connect("192.0.2.10"))
            assert answers_health(connect("192.0.2.11"))
        finally:
            for sock in opened:
                sock.close()


def test_every_connection_may_come_from_this_computer(identity: tls.TlsIdentity) -> None:
    # Tailscale passes every phone's connection on from 127.0.0.1.
    with capped_lan_server(identity, max_connections=32, secure=False) as server:
        held = [socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5) for _ in range(31)]
        try:
            _wait_for_health(server)
        finally:
            for sock in held:
                sock.close()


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
    transcriber = _LoadableStub()
    monkeypatch.setattr(server_module, "load_transcriber", lambda _config: (transcriber, None))
    results: dict[str, object] = {}
    original_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

    def probe_then_stop() -> None:
        identity = tls.load_identity(tmp_path / "tls")
        for _ in range(100):
            try:
                plain = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                plain.request("GET", "/health")
                response = plain.getresponse()
                results["plain"] = response.status
                response.read()
                raw = socket.create_connection(("127.0.0.1", lan_port), timeout=2)
                secure = http.client.HTTPConnection("127.0.0.1")
                secure.sock = trusting(identity).wrap_socket(raw, server_hostname=identity.hostname)
                secure.request("GET", "/health")
                response = secure.getresponse()
                results["lan"] = response.status
                response.read()
                # A Clip that went over Tailscale and comes again over Wi-Fi is still the same Clip.
                headers = {"Authorization": "Bearer main-secret", "X-Voice-For-Terminal-Clip": "one-clip"}
                for name, conn in (("plain again", plain), ("lan again", secure)):
                    conn.request("POST", "/dictate", body=b"audio", headers=headers)
                    results[name] = json.loads(conn.getresponse().read())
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

    transcript = {"text": "merhaba Claude Code"}
    assert results == {"plain": 200, "lan": 200, "plain again": transcript, "lan again": transcript}
    assert transcriber.received == [b"audio"]
    assert announced[0].startswith("start vft-") and announced[0].endswith(f":{lan_port}")
    assert announced[-1] == "stop"


@pytest.mark.parametrize(("taken", "address"), [("port", "127.0.0.1"), ("lan_port", "0.0.0.0")])
def test_a_port_in_use_is_noticed_before_the_model_is_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, taken: str, address: str
) -> None:
    loaded: list[object] = []
    monkeypatch.setattr(server_module, "load_transcriber", lambda config: loaded.append(config))
    with socket.create_server((address, 0)) as other:
        ports = {"port": _free_port(), "lan_port": _free_port(), taken: other.getsockname()[1]}
        config_file = tmp_path / "config.toml"
        config_file.write_text(
            f'token = "main-secret"\nport = {ports["port"]}\nlan_port = {ports["lan_port"]}\n', encoding="utf-8"
        )

        assert server_module.main(["--config", str(config_file)]) == 1

    assert loaded == []


def test_a_port_is_held_while_the_model_is_loading() -> None:
    with server_module.take_port(("127.0.0.1", 0)) as port:
        with pytest.raises(OSError):
            server_module.take_port(port.getsockname())


def test_a_port_with_connections_from_before_a_restart_is_taken_and_held() -> None:
    before = server_module.take_port(("127.0.0.1", 0))
    address = before.getsockname()
    server = VoiceForTerminalServer(address, token="secret", transcriber=StubTranscriber(), port=before)
    before.setblocking(True)
    with socket.create_connection(address, timeout=5) as client:
        accepted, _ = before.accept()
        # The side that closes first keeps the port busy for a while.
        accepted.close()
        assert client.recv(1) == b""
    server.server_close()

    with server_module.take_port(address):
        with pytest.raises(OSError):
            server_module.take_port(address)


def test_nobody_can_connect_while_the_model_is_loading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ports = [_free_port(), _free_port()]
    config_file = tmp_path / "config.toml"
    config_file.write_text(f'token = "main-secret"\nport = {ports[0]}\nlan_port = {ports[1]}\n', encoding="utf-8")
    refused: list[int] = []

    def load(_config: object) -> None:
        for port in ports:
            with pytest.raises(OSError):
                socket.create_connection(("127.0.0.1", port), timeout=5)
            refused.append(port)
        raise TranscriptionError("stop here")

    monkeypatch.setattr(server_module, "load_transcriber", load)

    assert server_module.main(["--config", str(config_file)]) == 1
    assert refused == ports


class _LoadableStub(StubTranscriber):
    def load(self) -> None:
        pass

    def transcribe(self, audio_bytes: bytes, *, language: str | None = None, initial_prompt: str | None = None) -> str:
        return super().transcribe(audio_bytes, language=language)
