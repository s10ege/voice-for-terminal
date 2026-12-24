"""Unit tests for the /voice for terminal HTTP receiver contract."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from contextlib import contextmanager
import hashlib
import hmac
import http.client
import io
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import Callable

import faster_whisper
import pytest

from voice_for_terminal import server as server_module, transcribe
from voice_for_terminal.paste import PasteError, Paster, paste_text
from voice_for_terminal.server import CHALLENGE_HEADER, LANGUAGE_HEADER, MAX_BODY_BYTES, VoiceForTerminalServer
from voice_for_terminal.transcribe import AudioDecodeError, TranscriptionError, WhisperTranscriber


class StubTranscriber:
    def __init__(self, handler: Callable[[bytes], str]) -> None:
        self._handler = handler
        self.received: list[bytes] = []
        self.received_languages: list[str | None] = []

    def transcribe(self, audio_bytes: bytes, *, language: str | None = None) -> str:
        self.received.append(audio_bytes)
        self.received_languages.append(language)
        return self._handler(audio_bytes)


@contextmanager
def running_server(
    *,
    token: str = "test-secret",
    transcribe_fn: Callable[[bytes], str] = lambda _b: "merhaba Claude Code",
    paste_enabled: bool = True,
    paster: Paster | None = None,
    max_body_bytes: int = MAX_BODY_BYTES,
    max_connections: int = 32,
) -> Iterator[tuple[tuple[str, int], StubTranscriber, list[str]]]:
    pasted: list[str] = []

    def default_paster(text: str, *, before_paste: Callable[[], None]) -> str:
        before_paste()
        pasted.append(text)
        return "stub"

    stub = StubTranscriber(transcribe_fn)
    server = VoiceForTerminalServer(
        ("127.0.0.1", 0),
        token=token,
        transcriber=stub,
        paste_enabled=paste_enabled,
        paster=paster or default_paster,
        max_body_bytes=max_body_bytes,
        max_connections=max_connections,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield (str(host), int(port)), stub, pasted
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _request(
    addr: tuple[str, int],
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str | bytes] | None = None,
    timeout: float = 5,
) -> tuple[int, dict[str, object]]:
    conn = http.client.HTTPConnection(addr[0], addr[1], timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


def test_max_body_limit_matches_contract() -> None:
    assert MAX_BODY_BYTES == 25 * 1024 * 1024


def test_health_requires_no_auth() -> None:
    with running_server() as (addr, _stub, _pasted):
        status, payload = _request(addr, "GET", "/health")
        assert status == 200
        assert payload == {"ok": True}


CHALLENGE = base64.b64encode(bytes(range(32))).decode()


def _expected_answer(token: str, challenge: str, host: str) -> str:
    message = f"voice-for-terminal paired receiver v1\n{challenge}\n{host}".encode()
    return base64.b64encode(hmac.new(token.encode(), message, hashlib.sha256).digest()).decode()


@pytest.mark.parametrize("host,name", [
    ("example-host", "example-host"), ("Example-Host:8443", "example-host"), ("192.0.2.10:8766", "192.0.2.10"),
])
def test_health_answers_a_challenge_for_the_host_name_the_phone_asked_for(host: str, name: str) -> None:
    with running_server(token="test-sécret") as (addr, _stub, _pasted):
        status, payload = _request(addr, "GET", "/health", headers={CHALLENGE_HEADER: CHALLENGE, "Host": host})
        assert (status, payload) == (200, {"ok": True, "answer": _expected_answer("test-sécret", CHALLENGE, name)})


def test_the_answer_to_a_challenge_is_the_one_the_app_expects() -> None:
    # The same example as in ios/VoiceForTerminalTests/ReceiverCheckTests.swift.
    with running_server(token="example-token") as (addr, _stub, _pasted):
        _, payload = _request(addr, "GET", "/health", headers={CHALLENGE_HEADER: CHALLENGE, "Host": "example-host"})
        assert payload["answer"] == "u0BLmI8jokb2z5qAKIUm1qDgBrquoxZ+01AO5dfVcYQ="


@pytest.mark.parametrize("challenge", [
    "", base64.b64encode(bytes(15)).decode(), base64.b64encode(bytes(65)).decode(), "a" * 60_000,
    "not base64, " + CHALLENGE,
])
def test_health_refuses_a_challenge_of_the_wrong_length_or_form(challenge: str) -> None:
    with running_server() as (addr, _stub, _pasted):
        status, payload = _request(addr, "GET", "/health", headers={CHALLENGE_HEADER: challenge})
        assert (status, payload) == (400, {"error": f"unsupported {CHALLENGE_HEADER} value"})


def test_health_refuses_two_challenges() -> None:
    with running_server() as (addr, _stub, _pasted), socket.create_connection(addr, timeout=5) as conn:
        header = f"{CHALLENGE_HEADER}: {CHALLENGE}\r\n"
        conn.sendall(f"GET /health HTTP/1.1\r\nHost: x\r\n{header}{header}\r\n".encode())
        assert conn.recv(4096).startswith(b"HTTP/1.1 400 ")


def test_request_log_lines_hold_the_method_status_and_a_short_path(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.INFO)
    long = "x" * 60_000
    with running_server() as (addr, _stub, _pasted):
        assert _request(addr, "GET", "/health")[0] == 200
        assert _request(addr, "GET", f"/health?name={long}")[0] == 200
        assert _request(addr, "GET", f"/{long}")[0] == 404
        assert _request(addr, "POST", f"/dictate?name={long}", body=b"a")[0] == 401
        with socket.create_connection(addr, timeout=5) as conn:  # http.client cannot send these.
            conn.sendall(b"GET /\x9b\xff HTTP/1.1\r\nHost: x\r\n\r\n")
            assert conn.recv(4096).startswith(b"HTTP/1.1 404")
            conn.sendall(long.encode() + b" /health HTTP/1.1\r\nHost: x\r\n\r\n")
            assert conn.recv(4096).startswith(b"HTTP/1.1 405")
        with socket.create_connection(addr, timeout=5) as conn:
            conn.sendall(b"GET /health HTTP/1.1\r\nHost: " + b"\xff" * 60_000 + b"\r\n\r\n")
            assert conn.recv(4096).startswith(b"HTTP/1.1 400")

        with socket.create_connection(addr, timeout=5) as conn:
            conn.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer se\x01cret\r\n\r\n")
            assert conn.recv(4096).startswith(b"HTTP/1.1 400")
        for header in (b"Content-Length", b"Transfer-Encoding"):
            with socket.create_connection(addr, timeout=5) as conn:
                conn.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\n" + header + b": se\xffcret\r\n\r\n")
                assert conn.recv(4096).startswith(b"HTTP/1.1 400")

        def failing_get(_handler: object) -> None:
            raise RuntimeError("stub failure")

        monkeypatch.setattr(server_module.VoiceForTerminalHandler, "get", failing_get)
        with socket.create_connection(addr, timeout=5) as conn:
            conn.sendall(b"GET /\xff?name=secret HTTP/1.1\r\nHost: x\r\n\r\n")
            assert conn.recv(4096).startswith(b"HTTP/1.1 500")

    lines = [record.getMessage() for record in caplog.records if record.name != "asyncio"]
    assert lines[:4] == ["200 GET /health", "200 GET /health", "404 GET /" + "x" * 99, "401 POST /dictate"]
    assert lines[4:6] == ["404 GET /\\x9b\\xff", "405 xxxxxxxxxxxxxxxx /health"]
    assert lines[6:] == ["Malformed HTTP message from 127.0.0.1: Invalid Host header",
                         "Malformed HTTP message from 127.0.0.1: Invalid header value",
                         "Malformed HTTP message from 127.0.0.1: Only integer Content-Length is allowed",
                         "Malformed HTTP message from 127.0.0.1: Unsupported Transfer-Encoding",
                         "Uncaught exception GET /\\xff", "500 GET /\\xff"]
    assert max(map(len, lines)) <= 300


def test_the_log_file_stays_small_while_the_receiver_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server_module, "MAX_LOG_BYTES", 2000, raising=False)
    log_file, older = tmp_path / "receiver.log", tmp_path / "receiver.log.1"
    log_file.write_bytes(b"from an earlier version\n" * 1000)
    # Opened the way launchd and the Windows logon task do: append only.
    with open(log_file, "a", encoding="utf-8", buffering=1) as stream:
        handler = server_module._LogHandler(stream)
        log = logging.Logger("test")
        log.addHandler(handler)
        for number in range(500):
            log.info("line %d", number)
            assert log_file.stat().st_size <= 2000
            assert older.stat().st_size <= 2000
    kept = (older.read_text(encoding="utf-8") + log_file.read_text(encoding="utf-8")).splitlines()
    assert kept[-150:] == [f"line {number}" for number in range(350, 500)]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not delete an open file")
def test_a_deleted_log_file_stays_small_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_module, "MAX_LOG_BYTES", 2000)
    log_file = tmp_path / "receiver.log"
    with open(log_file, "a", encoding="utf-8", buffering=1) as stream:
        log_file.unlink()
        handler = server_module._LogHandler(stream)
        for number in range(500):
            handler.handle(logging.makeLogRecord({"msg": f"line {number}"}))
        assert os.fstat(stream.fileno()).st_size <= 2000
    assert not (tmp_path / "receiver.log.1").exists()


@pytest.mark.parametrize("stream", [None, io.StringIO()], ids=["no-stream", "not-a-file"])
def test_the_log_handler_accepts_a_stream_that_is_no_file(
    stream: io.StringIO | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stderr", None)
    server_module._LogHandler(stream).handle(logging.makeLogRecord({"msg": "hello"}))
    assert stream is None or stream.getvalue() == "hello\n"


def test_unknown_routes_return_404() -> None:
    with running_server() as (addr, _stub, _pasted):
        status, _ = _request(addr, "GET", "/missing")
        assert status == 404
        status, _ = _request(addr, "POST", "/missing", body=b"abc")
        assert status == 404


def test_dictate_rejects_missing_and_wrong_auth() -> None:
    with running_server(token="correct-token") as (addr, stub, pasted):
        for headers in (
            {"Content-Type": "audio/mp4"},
            {"Content-Type": "audio/mp4", "Authorization": "Bearer wrong-token"},
            {"Content-Type": "audio/mp4", "Authorization": "Basic YWRtaW46cGFzcw=="},
            {"Content-Type": "audio/mp4", "Authorization": "Bearer "},
        ):
            status, payload = _request(addr, "POST", "/dictate", body=b"fake-m4a", headers=headers)
            assert status == 401
            assert "error" in payload
        assert stub.received == []
        assert pasted == []


def test_dictate_rejects_non_ascii_wrong_token_with_401() -> None:
    with running_server(token="correct-token") as (addr, stub, pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"fake-m4a",
            headers={"Content-Type": "audio/mp4", "Authorization": "Bearer çok-gizli"},
        )
        assert status == 401
        assert "error" in payload
        assert stub.received == []
        assert pasted == []


def test_dictate_accepts_non_ascii_token_sent_as_utf8() -> None:
    with running_server(token="gizli-şifre") as (addr, stub, _pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"m4a-payload",
            headers={
                "Content-Type": "audio/mp4",
                "Authorization": "Bearer gizli-şifre".encode("utf-8"),
            },
        )
        assert status == 200
        assert payload == {"text": "merhaba Claude Code", "pasted": True}
        assert stub.received == [b"m4a-payload"]


def test_dictate_rejects_empty_body() -> None:
    with running_server() as (addr, stub, pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"",
            headers={"Authorization": "Bearer test-secret", "Content-Type": "audio/mp4"},
        )
        assert status == 400
        assert "error" in payload
        assert stub.received == []
        assert pasted == []


def test_dictate_rejects_body_over_limit() -> None:
    with running_server(max_body_bytes=64) as (addr, stub, pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"x" * 65,
            headers={"Authorization": "Bearer test-secret", "Content-Type": "audio/mp4"},
        )
        assert status == 413
        assert "error" in payload
        assert stub.received == []
        assert pasted == []


def wait_for_health(
    addr: tuple[str, int], *, request: Callable[[], tuple[int, dict[str, object]]] | None = None, timeout: float = 5
) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            assert (request() if request else _request(addr, "GET", "/health", timeout=2)) == (200, {"ok": True})
            return
        except (OSError, http.client.HTTPException):
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


@pytest.mark.parametrize("framing", [b"Content-Length: invalid", b"Content-Length: 1\r\nTransfer-Encoding: chunked"])
def test_malformed_framing_never_reaches_transcription_or_paste(framing: bytes) -> None:
    with running_server(max_connections=1) as (addr, stub, pasted):
        with socket.create_connection(addr, timeout=2) as conn:
            conn.sendall(b"POST /dictate HTTP/1.1\r\nHost: x\r\n" + framing + b"\r\n\r\nx")
            try:
                response = b""
                while chunk := conn.recv(4096):
                    response += chunk
                assert not response or response.startswith(b"HTTP/1.1 400")
            except ConnectionError:
                pass  # The library may close malformed HTTP before a reply is read.
        assert stub.received == pasted == []
        wait_for_health(addr)


def test_shutdown_and_close_are_safe_before_during_and_after_serve() -> None:
    errors: list[BaseException] = []

    def serve(server: VoiceForTerminalServer) -> None:
        try:
            server.serve_forever()
        except BaseException as exc:
            errors.append(exc)

    for mode in ("shutdown", "close", *(["race"] * 10)):
        server = VoiceForTerminalServer(("127.0.0.1", 0), token="t", transcriber=StubTranscriber(lambda _b: ""))
        if mode != "race":
            (server.shutdown if mode == "shutdown" else server.server_close)()
        thread = threading.Thread(target=serve, args=(server,), daemon=True)
        thread.start()
        if mode == "race":
            server.shutdown()
            server.shutdown()
            server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()
        server.shutdown()
        server.server_close()
    assert errors == []


def test_stop_does_not_wait_for_a_running_dictation_or_paste_it(caplog: pytest.LogCaptureFixture) -> None:
    started, release, workers = threading.Event(), threading.Event(), []

    def transcribe(_body: bytes) -> str:
        workers.append(threading.current_thread())
        started.set()
        release.wait(timeout=8)
        return "late"

    try:
        with running_server(transcribe_fn=transcribe) as (addr, _stub, pasted):
            conn = socket.create_connection(addr, timeout=2)
            conn.sendall(b"POST /dictate HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer test-secret\r\n"
                         b"Content-Length: 1\r\n\r\na")
            assert started.wait(timeout=2)
            stopping = time.monotonic()
        assert time.monotonic() - stopping < 1.5
        conn.close()
    finally:
        release.set()
        for worker in workers:
            worker.join(timeout=2)
    assert not workers[0].is_alive()
    assert pasted == []
    assert [record for record in caplog.records if record.exc_info] == []


def test_health_answers_while_a_dictation_is_transcribing() -> None:
    started, release = threading.Event(), threading.Event()

    def transcribe(_body: bytes) -> str:
        started.set()
        assert release.wait(timeout=5)
        return "done"

    with running_server(transcribe_fn=transcribe) as (addr, _stub, _pasted):
        results = []
        worker = threading.Thread(target=lambda: results.append(_request(
            addr, "POST", "/dictate", body=b"audio", headers={"Authorization": "Bearer test-secret"}
        )))
        worker.start()
        try:
            assert started.wait(timeout=2)
            assert _request(addr, "GET", "/health", timeout=2) == (200, {"ok": True})
            assert not release.is_set()
        finally:
            release.set()
            worker.join(timeout=2)
        assert results == [(200, {"text": "done", "pasted": True})]


def test_dictate_returns_400_on_undecodable_audio() -> None:
    def bad_audio(_data: bytes) -> str:
        raise AudioDecodeError("corrupt m4a")

    with running_server(transcribe_fn=bad_audio) as (addr, _stub, pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"not-a-valid-m4a",
            headers={"Authorization": "Bearer test-secret", "Content-Type": "audio/mp4"},
        )
        assert status == 400
        assert payload == {"error": "undecodable audio"}
        assert pasted == []


def test_dictate_says_when_a_clip_is_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    from test_transcribe import _encode_silence

    monkeypatch.setattr(transcribe, "MAX_CLIP_SECONDS", 10.0)
    long_clip = _encode_silence("wav", "pcm_s16le", 20)
    transcriber = WhisperTranscriber("no-model-is-loaded", device="cpu")
    with running_server(transcribe_fn=transcriber.transcribe) as (addr, _stub, pasted):
        status, payload = _request(
            addr, "POST", "/dictate", body=long_clip, headers={"Authorization": "Bearer test-secret"}
        )
    assert (status, payload) == (400, {"error": "audio is longer than 30 minutes"})
    assert pasted == []


def test_dictate_returns_503_on_transcription_failure() -> None:
    def failing_whisper(_data: bytes) -> str:
        raise TranscriptionError("CUDA OOM")

    with running_server(transcribe_fn=failing_whisper) as (addr, _stub, pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"valid-bytes",
            headers={"Authorization": "Bearer test-secret", "Content-Type": "audio/mp4"},
        )
        assert status == 503
        assert payload == {"error": "transcription failed"}
        assert pasted == []


def test_dictate_success_sanitizes_and_pastes() -> None:
    with running_server(
        transcribe_fn=lambda _b: "Bu branch'i commit edip\nPR açalım.\n"
    ) as (addr, stub, pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"m4a-payload",
            headers={"Authorization": "Bearer test-secret", "Content-Type": "audio/mp4"},
        )
        assert status == 200
        assert payload == {"text": "Bu branch'i commit edip PR açalım.", "pasted": True}
        assert stub.received == [b"m4a-payload"]
        assert pasted == ["Bu branch'i commit edip PR açalım."]


def test_dictate_skips_paste_when_disabled() -> None:
    with running_server(paste_enabled=False, transcribe_fn=lambda _b: "hello") as (
        addr,
        _stub,
        pasted,
    ):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"m4a-payload",
            headers={"Authorization": "Bearer test-secret", "Content-Type": "audio/mp4"},
        )
        assert status == 200
        assert payload == {"text": "hello"}
        assert pasted == []


def test_dictate_returns_200_even_if_paste_fails() -> None:
    def broken_paster(_text: str, *, before_paste: Callable[[], None]) -> str:
        before_paste()
        raise PasteError("no Wayland display")

    with running_server(
        transcribe_fn=lambda _b: "merhaba",
        paster=broken_paster,
    ) as (addr, _stub, _pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"m4a-payload",
            headers={"Authorization": "Bearer test-secret", "Content-Type": "audio/mp4"},
        )
        assert status == 200
        assert payload == {"text": "merhaba", "pasted": False}


def _timed_out_run(cmd: list[str], **_kwargs: object) -> None:
    raise subprocess.TimeoutExpired(cmd, 5.0)


@pytest.mark.parametrize(
    ("command", "run"),
    [
        # Python refuses the unknown option --universal, so this real command fails with the Transcript as argument.
        (sys.executable, subprocess.run),
        ("/missing/omarchy-clipboard-paste-text", subprocess.run),
        ("/fake/omarchy-clipboard-paste-text", _timed_out_run),
    ],
    ids=["failed", "missing", "timed-out"],
)
def test_failed_omarchy_paste_keeps_the_transcript_out_of_the_log(
    command: str,
    run: Callable[..., object],
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    transcript = "gizli dünya passphrase"

    def omarchy_paster(text: str, *, before_paste: Callable[[], None]) -> str:
        return paste_text(text, which=lambda _name: command, run=run, platform="linux", before_paste=before_paste)

    with running_server(transcribe_fn=lambda _b: transcript, paster=omarchy_paster) as (addr, _stub, _pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"m4a-payload",
            headers={"Authorization": "Bearer test-secret", "Content-Type": "audio/mp4"},
        )

    assert (status, payload) == (200, {"text": transcript, "pasted": False})
    assert "Paste failed (still returning transcript): omarchy universal paste failed: " in caplog.text
    logged = caplog.text + "".join(capfd.readouterr())
    for word in transcript.split():
        assert word not in logged


def test_dictate_rejects_chunked_body_without_content_length() -> None:
    with running_server() as (addr, stub, pasted):
        conn = http.client.HTTPConnection(addr[0], addr[1], timeout=5)
        try:
            conn.putrequest("POST", "/dictate")
            conn.putheader("Authorization", "Bearer test-secret")
            conn.putheader("Content-Type", "audio/mp4")
            conn.putheader("Transfer-Encoding", "chunked")
            conn.endheaders()
            conn.send(b"5\r\nhello\r\n6\r\n-world\r\n0\r\n\r\n")
            resp = conn.getresponse()
            payload = json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

        assert resp.status == 400
        assert "error" in payload
        assert stub.received == []
        assert pasted == []


def test_dictate_without_language_header_passes_none() -> None:
    with running_server(transcribe_fn=lambda _b: "merhaba") as (addr, stub, pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"m4a-payload",
            headers={"Authorization": "Bearer test-secret", "Content-Type": "audio/mp4"},
        )
        assert status == 200
        assert payload == {"text": "merhaba", "pasted": True}
        assert stub.received_languages == [None]
        assert pasted == ["merhaba"]


@pytest.mark.parametrize(
    ("header_name", "header_value", "expected_lang"),
    [
        (LANGUAGE_HEADER, "tr", "tr"),
        (LANGUAGE_HEADER, "en", "en"),
        ("x-voice-for-terminal-language", "tr", "tr"),
        (LANGUAGE_HEADER, " en ", "en"),
    ],
)
def test_dictate_accepts_valid_language_header(
    header_name: str, header_value: str, expected_lang: str
) -> None:
    with running_server(transcribe_fn=lambda _b: "hello") as (addr, stub, pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"m4a-payload",
            headers={
                "Authorization": "Bearer test-secret",
                "Content-Type": "audio/mp4",
                header_name: header_value,
            },
        )
        assert status == 200
        assert payload == {"text": "hello", "pasted": True}
        assert stub.received_languages == [expected_lang]
        assert pasted == ["hello"]


@pytest.mark.parametrize(
    "bad_value",
    [
        "",
        "   ",
        "xx",
        "auto",
        "TR",
        "En",
        "de",
        "yue",
        "turkish",
        "english",
        "tr-TR",
        "en_US",
        "tr, en",
        "türkçe".encode("utf-8"),
    ],
)
def test_dictate_rejects_invalid_language_header_with_400_and_no_paste(
    bad_value: str | bytes,
) -> None:
    with running_server(transcribe_fn=lambda _b: "should not paste") as (addr, stub, pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"m4a-payload",
            headers={
                "Authorization": "Bearer test-secret",
                "Content-Type": "audio/mp4",
                LANGUAGE_HEADER: bad_value,
            },
        )
        assert status == 400
        assert "error" in payload
        assert LANGUAGE_HEADER in str(payload["error"])
        assert stub.received == []
        assert stub.received_languages == []
        assert pasted == []


def test_dictate_rejects_duplicate_language_headers_with_400_and_no_paste() -> None:
    with running_server(transcribe_fn=lambda _b: "should not paste") as (addr, stub, pasted):
        body = b"m4a-payload"
        conn = http.client.HTTPConnection(addr[0], addr[1], timeout=5)
        try:
            conn.putrequest("POST", "/dictate")
            conn.putheader("Authorization", "Bearer test-secret")
            conn.putheader("Content-Type", "audio/mp4")
            conn.putheader("Content-Length", str(len(body)))
            conn.putheader(LANGUAGE_HEADER, "tr")
            conn.putheader(LANGUAGE_HEADER, "en")
            conn.endheaders(body)
            resp = conn.getresponse()
            payload = json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

        assert resp.status == 400
        assert "error" in payload
        assert stub.received == []
        assert pasted == []


def test_dictate_language_header_overrides_transcriber_config_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from voice_for_terminal.client import encode_pcm16_to_m4a

    seen_languages: list[str | None] = []
    pasted: list[str] = []

    class FakeWhisperModel:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def transcribe(self, audio: object, **kwargs: object):
            lang = kwargs.get("language")
            seen_languages.append(lang if isinstance(lang, str) or lang is None else str(lang))
            info = SimpleNamespace(duration=0.5, language=lang or "tr", language_probability=1.0)
            return iter([SimpleNamespace(text=f"ok-{lang}")]), info

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisperModel)
    transcriber = WhisperTranscriber("large-v3-turbo", device="cpu", language="tr")

    def stub_paster(text: str, *, before_paste: Callable[[], None]) -> str:
        before_paste()
        pasted.append(text)
        return "stub"

    server = VoiceForTerminalServer(
        ("127.0.0.1", 0),
        token="test-secret",
        transcriber=transcriber,
        paste_enabled=True,
        paster=stub_paster,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        addr = (str(host), int(port))
        audio = encode_pcm16_to_m4a(b"\x00\x00" * 8000)

        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=audio,
            headers={
                "Authorization": "Bearer test-secret",
                "Content-Type": "audio/mp4",
                LANGUAGE_HEADER: "en",
            },
        )
        assert status == 200
        assert payload == {"text": "ok-en", "pasted": True}

        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=audio,
            headers={
                "Authorization": "Bearer test-secret",
                "Content-Type": "audio/mp4",
            },
        )
        assert status == 200
        assert payload == {"text": "ok-tr", "pasted": True}

        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=audio,
            headers={
                "Authorization": "Bearer test-secret",
                "Content-Type": "audio/mp4",
                LANGUAGE_HEADER: "invalid-lang",
            },
        )
        assert status == 400
        assert "error" in payload
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert seen_languages == ["en", "tr"]
    assert pasted == ["ok-en", "ok-tr"]


def test_overlapping_dictations_each_reach_the_wayland_paste_once() -> None:
    clipboard: list[str] = []
    pasted: list[str] = []

    def fake_run(cmd: list[str], **kwargs: object) -> None:
        tool = cmd[0].rsplit("/", 1)[-1]
        if tool == "wl-copy" and "--primary" not in cmd:
            clipboard[:] = [kwargs["input"].decode("utf-8")]  # type: ignore[union-attr]
        elif tool == "wtype":
            pasted.append(clipboard[0])

    def wayland_paster(text: str, *, before_paste: Callable[[], None]) -> str:
        return paste_text(
            text,
            which=lambda name: None if name == "omarchy-clipboard-paste-text" else f"/fake/{name}",
            run=fake_run,
            sleep=lambda _s: time.sleep(0.1),
            platform="linux",
            before_paste=before_paste,
        )

    with running_server(transcribe_fn=lambda audio: audio.decode(), paster=wayland_paster) as (addr, _stub, _p):
        results: list[int] = []

        def dictate(audio: bytes) -> None:
            status, _ = _request(
                addr,
                "POST",
                "/dictate",
                body=audio,
                headers={"Authorization": "Bearer test-secret", "Content-Type": "audio/mp4"},
            )
            results.append(status)

        threads = [threading.Thread(target=dictate, args=(word,)) for word in (b"alpha", b"bravo")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)

    assert results == [200, 200]
    assert sorted(pasted) == ["alpha", "bravo"]
