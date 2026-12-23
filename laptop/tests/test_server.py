"""Unit tests for the /voice for terminal HTTP receiver contract."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import http.client
import json
import logging
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import Callable

import faster_whisper
import pytest

from voice_for_terminal.paste import PasteError, paste_text
from voice_for_terminal.server import LANGUAGE_HEADER, MAX_BODY_BYTES, VoiceForTerminalServer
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
    paster: Callable[[str], str] | None = None,
    max_body_bytes: int = MAX_BODY_BYTES,
) -> Iterator[tuple[tuple[str, int], StubTranscriber, list[str]]]:
    pasted: list[str] = []

    def default_paster(text: str) -> str:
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
) -> tuple[int, dict[str, object]]:
    conn = http.client.HTTPConnection(addr[0], addr[1], timeout=5)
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
        assert payload == {"text": "merhaba Claude Code"}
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


@pytest.mark.parametrize(
    ("path", "extra_headers", "expected_status"),
    [
        ("/dictate", {"Authorization": "Bearer wrong-token"}, 401),
        ("/dictate", {LANGUAGE_HEADER: "yue"}, 400),
        ("/dictate", {"Content-Length": "invalid"}, 400),
        ("/dictate", {"Transfer-Encoding": "chunked"}, 400),
        ("/dictate", {}, 413),
        ("/missing", {}, 404),
    ],
)
def test_rejection_reaches_a_client_that_is_still_uploading(
    path: str, extra_headers: dict[str, str | bytes], expected_status: int
) -> None:
    # Larger than the socket buffers, so the upload only completes if the server keeps reading.
    body = b"\n" * (16 * 1024 * 1024)
    with running_server(max_body_bytes=1024) as (addr, stub, pasted):
        status, payload = _request(
            addr,
            "POST",
            path,
            body=body,
            headers={"Authorization": "Bearer test-secret", **extra_headers},
        )
        assert status == expected_status
        assert "error" in payload
        assert stub.received == []
        assert pasted == []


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
        assert payload == {"text": "Bu branch'i commit edip PR açalım."}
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
    def broken_paster(_text: str) -> str:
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
        assert payload == {"text": "merhaba"}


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

    def omarchy_paster(text: str) -> str:
        return paste_text(text, which=lambda _name: command, run=run, platform="linux")

    with running_server(transcribe_fn=lambda _b: transcript, paster=omarchy_paster) as (addr, _stub, _pasted):
        status, payload = _request(
            addr,
            "POST",
            "/dictate",
            body=b"m4a-payload",
            headers={"Authorization": "Bearer test-secret", "Content-Type": "audio/mp4"},
        )

    assert (status, payload) == (200, {"text": transcript})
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
        assert payload == {"text": "merhaba"}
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
        assert payload == {"text": "hello"}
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

    def stub_paster(text: str) -> str:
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
        assert payload == {"text": "ok-en"}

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
        assert payload == {"text": "ok-tr"}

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

    def wayland_paster(text: str) -> str:
        return paste_text(
            text,
            which=lambda name: None if name == "omarchy-clipboard-paste-text" else f"/fake/{name}",
            run=fake_run,
            sleep=lambda _s: time.sleep(0.1),
            platform="linux",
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
