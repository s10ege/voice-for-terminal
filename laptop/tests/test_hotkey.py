"""Test the Start-Dictation shortcut at the Carbon boundary without registering real hot keys."""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from voice_for_terminal import hotkey
from voice_for_terminal.config import Config, ConfigError, load_config
from voice_for_terminal.hotkey import SHORTCUT_CHOICES, parse_shortcut, register_start_dictation
from voice_for_terminal.macos import MacHotkeys, MacMainLoop


CTRL, ALT, CMD, SHIFT = 1 << 12, 1 << 11, 1 << 8, 1 << 9


def _config(tmp_path: Path, shortcut: str = "cmd+ctrl+v", topic: str = "https://ntfy.example/topic") -> Config:
    path = tmp_path / "config.toml"
    path.write_text(f'ntfy_topic_url = "{topic}"\n', encoding="utf-8")
    return Config(start_dictation_shortcut=shortcut, ntfy_topic_url=topic, config_path=path)


def _backend(keycode: int | None = 47) -> Mock:
    backend = Mock()
    backend.keycode_for.return_value = keycode
    return backend


def _register(config: Config, backend: Mock, send: Mock | None = None):
    send = send or Mock(return_value=0)
    registered = register_start_dictation(
        config, backend=backend, send=send, spawn=lambda task: task(), platform="darwin"
    )
    return registered, send


def test_config_reads_the_shortcut_and_defaults_to_none(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('start_dictation_shortcut = "cmd+ctrl+v"\n', encoding="utf-8")
    assert load_config(path).start_dictation_shortcut == "cmd+ctrl+v"
    path.write_text("", encoding="utf-8")
    assert load_config(path).start_dictation_shortcut == ""


def test_super_is_a_linux_modifier_rejected_elsewhere() -> None:
    assert parse_shortcut("super+shift+v", platform="linux").key == "v"
    for platform in ("darwin", "win32"):
        with pytest.raises(ConfigError, match="super is for Linux only"):
            parse_shortcut("super+shift+v", platform=platform)


@pytest.mark.parametrize(
    ("text", "modifiers", "key"),
    [("ctrl+alt+v", CTRL | ALT, "v"), ("Cmd+Shift+Alt+B", CMD | SHIFT | ALT, "b"), ("ctrl+d", CTRL, "d")],
)
def test_parse_shortcut(text: str, modifiers: int, key: str) -> None:
    assert parse_shortcut(text) == hotkey.Shortcut(modifiers, key)


@pytest.mark.parametrize("text", ["v", "shift+v", "ctrl+alt", "ctrl+space", "hyper+v", "option+v", "control+v", "ctrl+ü", "ctrl+7", ""])
def test_parse_shortcut_rejects_unsafe_or_unknown(text: str) -> None:
    with pytest.raises(ConfigError):
        parse_shortcut(text)


def test_every_offered_choice_is_valid_with_one_default() -> None:
    assert len(SHORTCUT_CHOICES) == 5
    assert SHORTCUT_CHOICES[0][0] == hotkey.DEFAULT_SHORTCUT
    for value, _label in SHORTCUT_CHOICES:
        shortcut = parse_shortcut(value)
        assert not (shortcut.modifiers & CTRL and shortcut.modifiers & ALT), "VoiceOver modifier"
        assert not (shortcut.modifiers == CMD | CTRL and shortcut.key in "dfq"), "built-in macOS shortcut"


def test_registers_the_layout_keycode_not_a_fixed_one(tmp_path: Path) -> None:
    backend = _backend(keycode=47)
    registered, _ = _register(_config(tmp_path, "ctrl+alt+v"), backend)
    assert registered is not None
    backend.keycode_for.assert_called_once_with("v", command=False)
    assert backend.register.call_args.args[:2] == (47, CTRL | ALT)


def test_cmd_shortcut_uses_the_key_that_types_it_while_cmd_is_held(tmp_path: Path) -> None:
    backend = _backend(keycode=9)
    _register(_config(tmp_path, "cmd+ctrl+v"), backend)
    backend.keycode_for.assert_called_once_with("v", command=True)
    assert backend.register.call_args.args[:2] == (9, CMD | CTRL)


def test_layout_switch_moves_the_hot_key_to_the_new_key(tmp_path: Path) -> None:
    backend = _backend(keycode=9)
    registered, send = _register(_config(tmp_path), backend)
    assert registered is not None
    registered.refresh()
    assert backend.register.call_count == 1
    backend.unregister.assert_not_called()

    backend.keycode_for.return_value = 8  # Turkish F
    backend.reset_mock()
    registered.refresh()
    registered.refresh()
    assert [name for name, _, _ in backend.mock_calls if name != "keycode_for"] == ["unregister", "register"]
    assert backend.register.call_args.args[:2] == (8, CMD | CTRL)
    backend.register.call_args.args[2]()
    send.assert_called_once()


def test_layout_switch_recovers_after_a_layout_without_the_key(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    backend = _backend(keycode=None)
    with caplog.at_level(logging.WARNING):
        registered, _ = _register(_config(tmp_path), backend)
        assert registered is not None
        registered.refresh()
    assert caplog.text.count("not active") == 1
    backend.register.assert_not_called()
    backend.keycode_for.return_value = 47
    registered.refresh()
    assert backend.register.call_args.args[:2] == (47, CMD | CTRL)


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


def test_unavailable_hotkey_logs_one_warning_without_crashing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    backend = _backend()
    backend.register.side_effect = OSError("macOS refused the key (error -9878)")
    with caplog.at_level(logging.WARNING):
        registered, _ = _register(_config(tmp_path), backend)
        assert registered is not None
        registered.refresh()
    assert caplog.text.count("not active") == 1 and "-9878" in caplog.text
    assert "start_dictation_shortcut" in caplog.text and str(tmp_path / "config.toml") in caplog.text
    assert "install.sh" not in caplog.text


@pytest.mark.parametrize("shortcut", ["nonsense", "ctrl+ü"])
def test_invalid_shortcut_is_a_warning_not_a_crash(tmp_path: Path, shortcut: str) -> None:
    backend = _backend(keycode=None)
    assert _register(_config(tmp_path, shortcut), backend)[0] is None
    backend.register.assert_not_called()


def test_choices_command_lists_the_five_choices(capsys: pytest.CaptureFixture[str]) -> None:
    with patch.object(sys, "platform", "darwin" if sys.platform == "darwin" else "linux"):
        assert hotkey.main(["choices"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split("\t")[0] for line in lines] == [value for value, _ in SHORTCUT_CHOICES]


def test_main_loop_sends_a_received_event_to_its_handlers_and_releases_it() -> None:
    carbon = Mock()
    carbon.GetEventDispatcherTarget.return_value = 5
    stop = threading.Event()

    def receive(_count, _types, _timeout, pull, event) -> int:
        if carbon.ReceiveNextEvent.call_count > 1:
            stop.set()
            return -9875  # eventLoopTimedOutErr
        assert pull
        event._obj.value = 77
        return 0

    carbon.ReceiveNextEvent.side_effect = receive
    refresh = Mock()
    with patch("ctypes.CDLL", return_value=carbon):
        MacMainLoop().run(stop, refresh)

    (event, target), _ = carbon.SendEventToEventTarget.call_args
    assert (event.value, target) == (77, 5)
    assert carbon.SendEventToEventTarget.call_count == 1
    assert [args.args[0].value for args in carbon.ReleaseEvent.call_args_list] == [77]
    assert refresh.call_count == 2


def test_mac_hotkeys_register_press_and_release_through_carbon() -> None:
    carbon = Mock()
    carbon.InstallEventHandler.return_value = 0

    def register(*args: object) -> int:
        args[-1]._obj.value = 1000 + args[0]  # type: ignore[attr-defined, operator]
        return 0

    carbon.RegisterEventHotKey.side_effect = register
    with patch("ctypes.CDLL", return_value=carbon):
        hotkeys = MacHotkeys(layout=Mock())
    hotkeys.unregister()
    carbon.UnregisterEventHotKey.assert_not_called()

    pressed = Mock()
    hotkeys.register(9, CMD | CTRL, Mock())
    hotkeys.unregister()
    hotkeys.register(8, CMD | CTRL, pressed)

    assert carbon.InstallEventHandler.call_count == 1
    assert [args.args[0].value for args in carbon.UnregisterEventHotKey.call_args_list] == [1009]
    assert carbon.RegisterEventHotKey.call_args.args[:2] == (8, CMD | CTRL)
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
