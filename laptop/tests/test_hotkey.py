"""Test the Start-Dictation shortcut at the Carbon boundary without registering real hot keys."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from voice_for_terminal import hotkey
from voice_for_terminal.config import Config, ConfigError, load_config
from voice_for_terminal.hotkey import SHORTCUT_CHOICES, parse_shortcut, register_start_dictation
from voice_for_terminal.macos import MacHotkeys


CTRL, ALT, CMD, SHIFT = 1 << 12, 1 << 11, 1 << 8, 1 << 9


def _config(tmp_path: Path, shortcut: str = "ctrl+alt+v", topic: str = "https://ntfy.example/topic") -> Config:
    path = tmp_path / "config.toml"
    path.write_text(f'ntfy_topic_url = "{topic}"\n', encoding="utf-8")
    return Config(start_dictation_shortcut=shortcut, ntfy_topic_url=topic, config_path=path)


def _backend(keycode: int | None = 47) -> Mock:
    backend = Mock()
    backend.keycode_for.return_value = keycode
    return backend


def _register(config: Config, backend: Mock, send: Mock | None = None):
    send = send or Mock(return_value=0)
    return register_start_dictation(config, backend=backend, send=send, spawn=lambda task: task()), send


def test_config_reads_the_shortcut_and_defaults_to_none(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('start_dictation_shortcut = "cmd+ctrl+v"\n', encoding="utf-8")
    assert load_config(path).start_dictation_shortcut == "cmd+ctrl+v"
    path.write_text("", encoding="utf-8")
    assert load_config(path).start_dictation_shortcut == ""


@pytest.mark.parametrize(
    ("text", "modifiers", "key"),
    [("ctrl+alt+v", CTRL | ALT, "v"), ("Cmd+Shift+Option+7", CMD | SHIFT | ALT, "7"), ("control+d", CTRL, "d")],
)
def test_parse_shortcut(text: str, modifiers: int, key: str) -> None:
    assert parse_shortcut(text) == hotkey.Shortcut(modifiers, key)


@pytest.mark.parametrize("text", ["v", "shift+v", "ctrl+alt", "ctrl+space", "hyper+v", "ctrl+ü", ""])
def test_parse_shortcut_rejects_unsafe_or_unknown(text: str) -> None:
    with pytest.raises(ConfigError):
        parse_shortcut(text)


def test_every_offered_choice_is_valid_with_one_default() -> None:
    assert len(SHORTCUT_CHOICES) == 5
    assert SHORTCUT_CHOICES[0][0] == hotkey.DEFAULT_SHORTCUT
    for value, _label in SHORTCUT_CHOICES:
        shortcut = parse_shortcut(value)
        assert shortcut.modifiers & (CTRL | ALT | CMD)
        assert (shortcut.key, shortcut.modifiers) != (" ", CMD)


def test_registers_the_layout_keycode_not_a_fixed_one(tmp_path: Path) -> None:
    backend = _backend(keycode=47)
    registered, _ = _register(_config(tmp_path, "ctrl+alt+v"), backend)
    assert registered is not None
    backend.keycode_for.assert_called_once_with("v")
    assert backend.register.call_args.args[:2] == (47, CTRL | ALT)


def test_no_shortcut_registers_nothing(tmp_path: Path) -> None:
    backend = _backend()
    assert _register(_config(tmp_path, ""), backend)[0] is None
    backend.register.assert_not_called()


def test_press_sends_speak_now_with_the_config(tmp_path: Path) -> None:
    config = _config(tmp_path)
    backend = _backend()
    _, send = _register(config, backend)
    backend.register.call_args.args[2]()
    send.assert_called_once_with(["--config", str(config.config_path)])


def test_press_without_topic_logs_how_to_set_it_and_sends_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config = _config(tmp_path, topic="")
    backend = _backend()
    with caplog.at_level(logging.WARNING):
        _, send = _register(config, backend)
        assert "ntfy_topic_url" in caplog.text and str(config.config_path) in caplog.text
        caplog.clear()
        backend.register.call_args.args[2]()
        assert "ntfy_topic_url" in caplog.text
    send.assert_not_called()


def test_press_reads_a_topic_added_after_startup(tmp_path: Path) -> None:
    config = _config(tmp_path, topic="")
    backend = _backend()
    _, send = _register(config, backend)
    config.config_path.write_text('ntfy_topic_url = "https://ntfy.example/t"\n', encoding="utf-8")
    backend.register.call_args.args[2]()
    send.assert_called_once()


def test_failed_notification_is_logged_not_raised(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    backend = _backend()
    _register(_config(tmp_path), backend, send=Mock(return_value=1))
    with caplog.at_level(logging.WARNING):
        backend.register.call_args.args[2]()
    assert "notification failed" in caplog.text


def test_unavailable_hotkey_logs_a_warning_and_returns_none(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    backend = _backend()
    backend.register.side_effect = OSError("macOS refused the key (error -9878)")
    with caplog.at_level(logging.WARNING):
        registered, _ = _register(_config(tmp_path), backend)
    assert registered is None
    assert "not active" in caplog.text and "-9878" in caplog.text


@pytest.mark.parametrize("shortcut", ["nonsense", "ctrl+ü"])
def test_invalid_or_untypeable_shortcut_is_a_warning_not_a_crash(tmp_path: Path, shortcut: str) -> None:
    backend = _backend(keycode=None)
    assert _register(_config(tmp_path, shortcut), backend)[0] is None
    backend.register.assert_not_called()


def test_run_pumps_until_stopped() -> None:
    backend = _backend()
    stop = threading.Event()
    backend.pump.side_effect = lambda _seconds: stop.set()
    hotkey.StartDictationHotkey(backend).run(stop)
    backend.pump.assert_called_once()


def test_choices_command_lists_the_five_choices(capsys: pytest.CaptureFixture[str]) -> None:
    assert hotkey.main(["choices"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split("\t")[0] for line in lines] == [value for value, _ in SHORTCUT_CHOICES]


def test_mac_hotkeys_register_through_carbon_and_dispatch_a_press() -> None:
    carbon = Mock()
    carbon.InstallEventHandler.return_value = 0
    carbon.RegisterEventHotKey.return_value = 0
    carbon.GetEventParameter.return_value = 0
    with patch("ctypes.CDLL", return_value=carbon):
        hotkeys = MacHotkeys(layout=Mock())
    pressed = Mock()
    hotkeys.register(47, CTRL | ALT, pressed)
    hotkeys.register(2, CTRL | ALT, Mock())
    assert carbon.InstallEventHandler.call_count == 1
    assert carbon.RegisterEventHotKey.call_args.args[:2] == (2, CTRL | ALT)

    def first_hot_key(*_args: object) -> int:
        _args[-1]._obj.id = 1  # type: ignore[attr-defined]
        return 0

    carbon.GetEventParameter.side_effect = first_hot_key
    assert hotkeys._on_event(0, 0, 0) == 0
    pressed.assert_called_once_with()


def test_mac_hotkeys_report_a_key_another_app_owns() -> None:
    carbon = Mock()
    carbon.InstallEventHandler.return_value = 0
    carbon.RegisterEventHotKey.return_value = -9878
    with patch("ctypes.CDLL", return_value=carbon):
        hotkeys = MacHotkeys(layout=Mock())
    with pytest.raises(OSError, match="-9878"):
        hotkeys.register(47, CTRL, Mock())
