"""Test macOS paste at the pbcopy and Quartz boundaries without posting real keys."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import Mock, call, patch

import pytest

from voice_for_terminal.macos import MacKeyboard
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
    with patch("ctypes.CDLL", return_value=actions):
        keyboard = MacKeyboard()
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
    # kVK_ANSI_V = 9, kCGEventFlagMaskCommand = 1 << 20, kCGHIDEventTap = 0.
    assert actions.CGEventCreateKeyboardEvent.call_args_list == [
        call(None, 9, True),
        call(None, 9, False),
    ]
    assert actions.CGEventSetFlags.call_args_list == [call("down", 1 << 20), call("up", 1 << 20)]
    assert actions.CGEventPost.call_args_list == [call(0, "down"), call(0, "up")]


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
