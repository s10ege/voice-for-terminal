"""Tests for the optional ntfy 'speak now' laptop shortcut helper."""

from __future__ import annotations

from contextlib import contextmanager
from urllib import request as urllib_request
import pytest

from voicebridge.notify import NotifyError, send_speak_now


def test_send_speak_now_posts_headers_and_optional_token() -> None:
    captured: list[urllib_request.Request] = []

    class FakeResponse:
        status = 200

    @contextmanager
    def fake_opener(req: urllib_request.Request, timeout: float = 5.0):
        assert timeout == 5.0
        captured.append(req)
        yield FakeResponse()

    send_speak_now(
        "https://ntfy.sh/test-topic",
        token="ntfy-secret",
        message="Speak now",
        opener=fake_opener,
    )

    assert len(captured) == 1
    req = captured[0]
    assert req.full_url == "https://ntfy.sh/test-topic"
    assert req.get_method() == "POST"
    assert req.data == b"Speak now"
    assert req.get_header("Authorization") == "Bearer ntfy-secret"
    assert req.get_header("Title") == "VoiceBridge"
    assert req.get_header("Priority") == "high"
    assert req.get_header("Tags") == "microphone"


def test_send_speak_now_rejects_bad_url() -> None:
    with pytest.raises(NotifyError, match="Invalid ntfy topic URL"):
        send_speak_now("not-a-url")


def test_send_speak_now_raises_on_http_error_status() -> None:
    class ErrorResponse:
        status = 403

    @contextmanager
    def fake_opener(_req: urllib_request.Request, timeout: float = 5.0):
        yield ErrorResponse()

    with pytest.raises(NotifyError, match="HTTP 403"):
        send_speak_now("https://ntfy.sh/test-topic", opener=fake_opener)
