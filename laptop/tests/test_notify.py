"""Tests for the optional ntfy 'speak now' laptop shortcut helper."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
from urllib import request as urllib_request
import pytest

from voice_for_terminal.notify import NotifyError, main, send_speak_now


@pytest.mark.parametrize(
    "click_url",
    [
        "",
        "voice-for-terminal://dictate",
        "voice-for-terminal://dictate?source=ntfy&lang=tr,en;x",
    ],
)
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
    assert req.get_header("Title") == "/voice for terminal"
    assert req.get_header("Priority") == "high"
    assert req.get_header("Tags") == "microphone"
    assert req.get_header("Click") == (click_url or None)
    actions = req.get_header("Actions")
    if click_url:
        assert json.loads(actions) == [{"action": "view", "label": "Record", "url": click_url}]
    else:
        assert actions is None


def test_send_speak_now_raises_on_http_error_status() -> None:
    class ErrorResponse:
        status = 403

    @contextmanager
    def fake_opener(_req: urllib_request.Request, timeout: float = 5.0):
        yield ErrorResponse()

    with pytest.raises(NotifyError, match="HTTP 403"):
        send_speak_now("https://ntfy.sh/test-topic", opener=fake_opener)


@pytest.mark.parametrize("name", ["Dikteçi", "Sesli Yazı"])
def test_main_rejects_non_ascii_click_url_before_sending(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        'ntfy_topic_url = "http://127.0.0.1:9/test-topic"\n'
        f'ntfy_click_url = "voice-for-terminal://dictate?name={name}"\n',
        encoding="utf-8",
    )

    assert main(["--config", str(cfg_file)]) == 1
    assert capsys.readouterr().err.startswith("voice-for-terminal-notify: ntfy_click_url must contain only ASCII")


def _run_main(monkeypatch: pytest.MonkeyPatch, cfg_file: Path) -> tuple[int, list[str]]:
    sent: list[str] = []

    def fake_send(_topic_url: str, *, click_url: str = "", **_kwargs: object) -> None:
        sent.append(click_url)

    monkeypatch.setattr("voice_for_terminal.notify.send_speak_now", fake_send)
    return main(["--config", str(cfg_file)]), sent


def test_main_defaults_click_url_to_the_app_link(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('ntfy_topic_url = "https://ntfy.sh/test-topic"\n', encoding="utf-8")

    code, sent = _run_main(monkeypatch, cfg_file)

    assert code == 0
    assert sent == ["voice-for-terminal://dictate"]
    assert capsys.readouterr().err == ""


def test_main_empty_click_url_sends_a_cue_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        'ntfy_topic_url = "https://ntfy.sh/test-topic"\nntfy_click_url = ""\n', encoding="utf-8"
    )

    code, sent = _run_main(monkeypatch, cfg_file)

    assert code == 0
    assert sent == [""]
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "legacy_url",
    [
        "shortcuts://run-shortcut?name=%2Fvoice%20for%20terminal",
        "shortcuts://run-shortcut?name=Yazı",
    ],
)
def test_main_replaces_a_legacy_shortcuts_link_and_warns(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    legacy_url: str,
) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        'ntfy_topic_url = "https://ntfy.sh/test-topic"\n'
        f'ntfy_click_url = "{legacy_url}"\n',
        encoding="utf-8",
    )

    code, sent = _run_main(monkeypatch, cfg_file)

    assert code == 0
    assert sent == ["voice-for-terminal://dictate"]
    err = capsys.readouterr().err
    assert err.startswith("voice-for-terminal-notify: the iOS Shortcut is being retired")
    assert "voice-for-terminal://dictate" in err
