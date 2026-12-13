"""Tests for the optional ntfy 'speak now' laptop shortcut helper."""

from __future__ import annotations

from contextlib import contextmanager
from urllib import request as urllib_request
import pytest

from voicebridge.notify import NotifyError, send_speak_now


@pytest.mark.parametrize("click_url", ["", "shortcuts://run-shortcut?name=VoiceBridge"])
def test_send_speak_now_posts_headers_and_optional_token(click_url: str) -> None:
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
        click_url=click_url,
        opener=fake_opener,
    )

    assert len(captured) == 1
    req = captured[0]
    assert req.full_url == "https://ntfy.sh/test-topic"
    assert req.get_method() == "POST"
    assert req.data == (b"Speak now - tap to dictate" if click_url else b"Speak now")
    assert req.get_header("Authorization") == "Bearer ntfy-secret"
    assert req.get_header("Title") == "VoiceBridge"
    assert req.get_header("Priority") == "high"
    assert req.get_header("Tags") == "microphone"
    assert req.get_header("Click") == (click_url or None)
    assert req.get_header("Actions") == (f"view, Record, {click_url}" if click_url else None)


def test_send_speak_now_raises_on_http_error_status() -> None:
    class ErrorResponse:
        status = 403

    @contextmanager
    def fake_opener(_req: urllib_request.Request, timeout: float = 5.0):
        yield ErrorResponse()

    with pytest.raises(NotifyError, match="HTTP 403"):
        send_speak_now("https://ntfy.sh/test-topic", opener=fake_opener)
