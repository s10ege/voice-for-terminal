"""Test macOS paste at the pbcopy and Quartz boundaries without posting real keys."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import Mock, call, patch

import pytest

from voice_for_terminal.macos import MacKeyboard, MacLayout, MacMainLoop, keycode_for_char
from voice_for_terminal.paste import PasteError, paste_text


_SYMBOLS = {
    "kAXTrustedCheckOptionPrompt": 101,
    "kCFBooleanTrue": 102,
    "kCFTypeDictionaryKeyCallBacks": 103,
    "kCFTypeDictionaryValueCallBacks": 104,
}


@pytest.fixture
def mac() -> Iterator[tuple[Mock, MacKeyboard]]:
    actions = Mock()
    layout = Mock()
    layout.keycode_for.return_value = 9
    with patch("ctypes.CDLL", return_value=actions):
        keyboard = MacKeyboard(layout=layout)
    actions.AXIsProcessTrusted.return_value = True
    actions.CGPreflightPostEventAccess.return_value = True
    with patch(
        "voice_for_terminal.macos._symbol",
        side_effect=lambda _library, name: ctypes.c_void_p(_SYMBOLS[name]),
    ):
        yield actions, keyboard


def test_macos_copies_one_line_then_sends_only_cmd_v(mac: tuple[Mock, MacKeyboard]) -> None:
    actions, keyboard = mac
    actions.CGEventCreateKeyboardEvent.side_effect = ["down", "up"]

    backend = paste_text(
        "  Merhaba dünya 🎙\r\nsecond\n\nthird\rlast\n",
        platform="darwin",
        run=actions.run,
        keyboard=keyboard,
    )

    assert backend == "macos"
    args, kwargs = actions.run.call_args
    assert args == (["/usr/bin/pbcopy"],)
    assert kwargs["input"] == "Merhaba dünya 🎙 second third last".encode("utf-8")
    assert kwargs["check"] is True
    assert kwargs["env"]["LC_ALL"] == "en_US.UTF-8"
    # kVK_ANSI_V = 9 here, as on QWERTY; kCGEventFlagMaskCommand = 1 << 20, kCGHIDEventTap = 0.
    assert actions.CGEventCreateKeyboardEvent.call_args_list == [
        call(None, 9, True),
        call(None, 9, False),
    ]
    assert actions.CGEventSetFlags.call_args_list == [call("down", 1 << 20), call("up", 1 << 20)]
    assert actions.CGEventPost.call_args_list == [call(0, "down"), call(0, "up")]


# Virtual keycode -> unshifted character, for the keys that differ on the layouts under test.
_QWERTY = {6: "z", 7: "x", 8: "c", 9: "v", 11: "b", 45: "n", 46: "m", 43: ",", 47: ".", 44: "/"}
_LAYOUTS = {
    "QWERTY": (_QWERTY, 9),
    "British": (_QWERTY, 9),
    "Turkish Q": (_QWERTY, 9),
    # Turkish F: J Ö V C Ç Z S B . , on the bottom row.
    "Turkish F": ({6: "j", 7: "ö", 8: "v", 9: "c", 11: "ç", 45: "z", 46: "s", 43: "b", 47: "."}, 8),
    # Dvorak: ; Q J K X B M W V Z on the bottom row.
    "Dvorak": ({6: ";", 7: "q", 8: "j", 9: "k", 11: "x", 45: "b", 46: "m", 43: "w", 47: "v", 44: "z"}, 47),
}


@pytest.mark.parametrize("name", _LAYOUTS)
def test_macos_presses_the_key_that_types_v_on_every_layout(
    mac: tuple[Mock, MacKeyboard], name: str
) -> None:
    actions, keyboard = mac
    table, expected = _LAYOUTS[name]
    keyboard._layout.keycode_for.side_effect = lambda char, command: keycode_for_char(char, [lambda code: table.get(code, "")])
    actions.CGEventCreateKeyboardEvent.side_effect = ["down", "up"]

    paste_text("hello\nthere", platform="darwin", run=actions.run, keyboard=keyboard)

    assert actions.CGEventCreateKeyboardEvent.call_args_list == [
        call(None, expected, True),
        call(None, expected, False),
    ]
    assert actions.run.call_args.kwargs["input"] == b"hello there"
    assert actions.CGEventSetFlags.call_args_list == [call("down", 1 << 20), call("up", 1 << 20)]
    assert actions.CGEventPost.call_count == 2


def test_macos_presses_nothing_and_keeps_the_clipboard_when_no_layout_types_v(
    mac: tuple[Mock, MacKeyboard],
) -> None:
    actions, keyboard = mac
    keyboard._layout.keycode_for.return_value = None
    with pytest.raises(PasteError, match="no key types 'v'.*on the clipboard"):
        paste_text("hello", platform="darwin", run=actions.run, keyboard=keyboard)
    actions.run.assert_called_once()
    assert actions.run.call_args.kwargs["input"] == b"hello"
    actions.CGEventPost.assert_not_called()


def _layout_with(
    carbon: Mock, tables: dict[int, dict[int, str]], command: dict[int, dict[int, str]] | None = None
) -> MacLayout:
    """A MacLayout over a fake Carbon: source n types tables[n], or command[n] while Cmd is held."""
    with patch("ctypes.CDLL", return_value=carbon):
        layout = MacLayout()
    carbon.TISCopyCurrentKeyboardLayoutInputSource.return_value = 1
    carbon.TISCopyCurrentASCIICapableKeyboardLayoutInputSource.return_value = 2
    carbon.TISGetInputSourceProperty.side_effect = lambda source, _key: source * 10 if tables[source] else None
    carbon.CFDataGetBytePtr.side_effect = lambda data: data
    carbon.LMGetKbdType.return_value = 40

    def translate(layout_ptr, keycode, _action, mods, kbd, options, _dead, _max, length, buffer):
        assert (kbd, options) == (40, 1)
        held = command if command and mods == 1 else tables
        char = held[layout_ptr // 10].get(keycode)
        if not char:
            return -1
        buffer[0] = ord(char)
        length._obj.value = 1
        return 0

    carbon.UCKeyTranslate.side_effect = translate
    return layout


def test_layout_reads_the_current_input_source_with_ucKeyTranslate() -> None:
    carbon = Mock()
    with patch("voice_for_terminal.macos._symbol", return_value=ctypes.c_void_p(7)):
        layout = _layout_with(carbon, {1: {47: "v", 9: "K"}, 2: {9: "v"}})
        assert layout.keycode_for("v") == 47
        assert layout.keycode_for("k") == 9


def test_layout_without_v_uses_the_ascii_capable_layout() -> None:
    carbon = Mock()
    with patch("voice_for_terminal.macos._symbol", return_value=ctypes.c_void_p(7)):
        layout = _layout_with(carbon, {1: {9: "в"}, 2: {9: "v"}})
        assert layout.keycode_for("v") == 9


def test_layout_without_any_layout_data_finds_nothing() -> None:
    carbon = Mock()
    with patch("voice_for_terminal.macos._symbol", return_value=ctypes.c_void_p(7)):
        layout = _layout_with(carbon, {1: {}, 2: {}})
        assert layout.keycode_for("v") is None


def test_command_lookup_uses_the_layer_typed_while_cmd_is_held() -> None:
    # Dvorak - QWERTY Command: "v" is on 47 alone, but Cmd+47 is Cmd+. and Cmd+V is on 9.
    carbon = Mock()
    with patch("voice_for_terminal.macos._symbol", return_value=ctypes.c_void_p(7)):
        layout = _layout_with(
            carbon, {1: {9: "k", 47: "v"}, 2: {47: "v"}}, command={1: {9: "v", 47: "."}, 2: {47: "v"}}
        )
        assert layout.keycode_for("v", command=True) == 9
        assert layout.keycode_for("v") == 47


def test_command_lookup_falls_back_to_the_unmodified_layer() -> None:
    carbon = Mock()
    with patch("voice_for_terminal.macos._symbol", return_value=ctypes.c_void_p(7)):
        layout = _layout_with(carbon, {1: {8: "v"}, 2: {9: "v"}}, command={1: {}, 2: {9: "v"}})
        assert layout.keycode_for("v", command=True) == 8


def test_paste_from_a_request_thread_reads_the_layout_on_the_main_thread(mac: tuple[Mock, MacKeyboard]) -> None:
    actions, keyboard = mac
    actions.CGEventCreateKeyboardEvent.side_effect = ["down", "up"]
    actions.ReceiveNextEvent.return_value = -9875  # eventLoopTimedOutErr
    threads: list[threading.Thread] = []

    def copy_source() -> int:
        threads.append(threading.current_thread())
        return 1

    with (
        patch("voice_for_terminal.macos._symbol", return_value=ctypes.c_void_p(7)),
        patch("ctypes.CDLL", return_value=actions),
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        keyboard._layout = _layout_with(actions, {1: {8: "v"}, 2: {9: "v"}})
        actions.TISCopyCurrentKeyboardLayoutInputSource.side_effect = copy_source
        stop = Event()
        paste = pool.submit(paste_text, "hello", platform="darwin", run=actions.run, keyboard=keyboard)
        paste.add_done_callback(lambda _done: stop.set())
        MacMainLoop().run(stop)

    assert paste.result() == "macos"
    assert threads == [threading.main_thread()]
    assert actions.CGEventCreateKeyboardEvent.call_args_list[0] == call(None, 8, True)


def test_paste_fails_without_pressing_keys_when_the_main_thread_does_not_answer(
    mac: tuple[Mock, MacKeyboard], monkeypatch: pytest.MonkeyPatch
) -> None:
    actions, keyboard = mac
    monkeypatch.setattr("voice_for_terminal.macos._MAIN_THREAD_TIMEOUT_SECONDS", 0.01)
    keyboard._layout = _layout_with(actions, {1: {9: "v"}, 2: {9: "v"}})
    with ThreadPoolExecutor(max_workers=1) as pool:
        paste = pool.submit(paste_text, "hello", platform="darwin", run=actions.run, keyboard=keyboard)
        with pytest.raises(PasteError, match="main thread"):
            paste.result()
    actions.TISCopyCurrentKeyboardLayoutInputSource.assert_not_called()
    actions.CGEventPost.assert_not_called()


@pytest.mark.parametrize("permission", ["AXIsProcessTrusted", "CGPreflightPostEventAccess"])
def test_macos_rechecks_permission_after_revocation_and_recovery(
    mac: tuple[Mock, MacKeyboard], permission: str
) -> None:
    actions, keyboard = mac
    check = getattr(actions, permission)
    check.side_effect = [True, False, True]

    paste_text("before", platform="darwin", run=actions.run, keyboard=keyboard)
    actions.reset_mock()
    with pytest.raises(PasteError, match="blocked") as error:
        paste_text("denied", platform="darwin", run=actions.run, keyboard=keyboard)
    assert "System Settings > Privacy & Security > Accessibility" in str(error.value)
    assert "The Transcript is on the clipboard and can be pasted by hand" in str(error.value)
    actions.run.assert_called_once()
    assert actions.run.call_args.args == (["/usr/bin/pbcopy"],)
    assert actions.run.call_args.kwargs["input"] == b"denied"
    actions.CGEventPost.assert_not_called()

    paste_text("after", platform="darwin", run=actions.run, keyboard=keyboard)
    assert actions.run.call_args.kwargs["input"] == b"after"
    assert actions.CGEventPost.call_count == 2


def test_macos_requests_access_once_per_receiver_run(mac: tuple[Mock, MacKeyboard]) -> None:
    actions, keyboard = mac
    actions.CFDictionaryCreate.return_value = "options"

    paste_text("allowed", platform="darwin", run=actions.run, keyboard=keyboard)
    actions.AXIsProcessTrustedWithOptions.assert_not_called()

    actions.AXIsProcessTrusted.return_value = False
    for _ in range(2):
        with pytest.raises(PasteError, match="blocked"):
            paste_text("denied", platform="darwin", run=actions.run, keyboard=keyboard)

    actions.AXIsProcessTrustedWithOptions.assert_called_once_with("options")
    _, keys, values, count, _, _ = actions.CFDictionaryCreate.call_args.args
    assert (keys[0], values[0], count) == (
        _SYMBOLS["kAXTrustedCheckOptionPrompt"],
        _SYMBOLS["kCFBooleanTrue"],
        1,
    )
    assert actions.CFRelease.call_args_list[-1] == call("options")


@pytest.mark.parametrize("framework", [True, False])
def test_macos_blocked_message_names_the_entry_to_switch_on(
    mac: tuple[Mock, MacKeyboard],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    framework: bool,
) -> None:
    actions, keyboard = mac
    actions.AXIsProcessTrusted.return_value = False
    prefix = tmp_path.resolve() / "Python.framework" / "Versions" / "3.12"
    launcher = prefix / "bin" / "python3.12"
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    app = prefix / "Resources" / "Python.app"
    if framework:
        app.mkdir(parents=True)
    monkeypatch.setattr(sys, "base_prefix", str(prefix))
    monkeypatch.setattr(sys, "executable", str(launcher))

    with pytest.raises(PasteError) as error:
        paste_text("denied", platform="darwin", run=actions.run, keyboard=keyboard)

    message = str(error.value)
    assert f"switch on the Receiver's Python ({app if framework else launcher})" in message
    assert 'add it with "+" if it is not listed, then dictate again' in message


def test_macos_silence_touches_nothing(mac: tuple[Mock, MacKeyboard]) -> None:
    actions, keyboard = mac
    assert paste_text(" \r\n\t ", platform="darwin", run=actions.run, keyboard=keyboard) == "noop"
    assert actions.mock_calls == []


def test_macos_clipboard_failure_sends_no_keys(mac: tuple[Mock, MacKeyboard]) -> None:
    actions, keyboard = mac
    actions.run.side_effect = subprocess.CalledProcessError(1, ["/usr/bin/pbcopy"])
    with pytest.raises(PasteError, match="pbcopy"):
        paste_text("hello", platform="darwin", run=actions.run, keyboard=keyboard)
    actions.CGEventPost.assert_not_called()


def test_macos_failed_key_up_creation_posts_nothing(mac: tuple[Mock, MacKeyboard]) -> None:
    actions, keyboard = mac
    actions.CGEventCreateKeyboardEvent.side_effect = ["down", None]
    with pytest.raises(PasteError, match="Quartz"):
        paste_text("hello", platform="darwin", run=actions.run, keyboard=keyboard)
    actions.CGEventPost.assert_not_called()
    actions.CFRelease.assert_called_once_with("down")


def test_macos_concurrent_dictations_do_not_interleave(mac: tuple[Mock, MacKeyboard]) -> None:
    actions, keyboard = mac
    first_copied, second_started, second_copied = Event(), Event(), Event()

    def copy(_cmd: list[str], **kwargs: object) -> None:
        if kwargs["input"] == b"first":
            first_copied.set()
            assert second_started.wait(5)
            assert not second_copied.wait(0.1)
        else:
            second_copied.set()

    actions.run.side_effect = copy
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(paste_text, "first", platform="darwin", run=actions.run, keyboard=keyboard)
        assert first_copied.wait(5)
        second_started.set()
        paste_text("second", platform="darwin", run=actions.run, keyboard=keyboard)
        first.result()

    copies_and_keys = [name for name, _, _ in actions.mock_calls if name in ("run", "CGEventPost")]
    assert copies_and_keys == ["run", "CGEventPost", "CGEventPost"] * 2


@pytest.mark.skipif(
    sys.platform != "darwin" or not os.environ.get("GITHUB_ACTIONS"),
    reason="use the macOS runner's clipboard without overwriting a developer's clipboard",
)
def test_macos_native_permission_check_and_clipboard_without_posting_keys() -> None:
    keyboard = MacKeyboard()
    assert isinstance(keyboard.can_post_events(), bool)
    keyboard.request_access_once()
    with (
        patch.object(keyboard, "can_post_events", return_value=True),
        patch.object(keyboard, "send_cmd_v"),
    ):
        paste_text("Merhaba dünya 🎙\nhello", keyboard=keyboard)
    assert subprocess.check_output(
        ["/usr/bin/pbpaste"], env={**os.environ, "LC_ALL": "en_US.UTF-8"}
    ) == "Merhaba dünya 🎙 hello".encode("utf-8")


@pytest.mark.skipif(
    sys.platform != "darwin" or not os.environ.get("GITHUB_ACTIONS"),
    reason="needs the macOS runner's US keyboard layout",
)
def test_macos_native_layout_lookup_finds_the_v_key() -> None:
    # Real Text Input Sources and UCKeyTranslate; kVK_ANSI_V = 9 types "v" on a US layout.
    assert MacLayout().keycode_for("v") == 9
