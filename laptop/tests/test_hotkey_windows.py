"""Test the Start-Dictation shortcut at the user32 boundary, plus the real calls on Windows."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from voice_for_terminal import hotkey, server, win32
from voice_for_terminal.config import Config
from voice_for_terminal.paste import paste_text
from voice_for_terminal.win32 import Foreground, WinHotkeys


# Published Win32 values, kept independent of the code under test.
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY = 0x0312
VK_RETURN, VK_SHIFT, VK_CONTROL, VK_INSERT, VK_V, VK_OEM_7 = 0x0D, 0x10, 0x11, 0x2D, 0x56, 0xDE


@dataclass(frozen=True)
class Layout:
    """What a keyboard layout does with the keys these tests care about."""

    name: str
    klid: str
    altgr: str  # Letters whose key types something while AltGr (Ctrl+Alt) is held.
    keys: dict[str, int] = field(default_factory=dict)  # Letters not on their own VK_A..VK_Z.
    default: str = "v"  # The letter of the choice marked as default.


US = Layout("US QWERTY", "00000409", "")
BRITISH = Layout("British", "00000809", "euioa")
TURKISH_Q = Layout("Turkish Q", "0000041f", "qetias", {"i": VK_OEM_7})
TURKISH_F = Layout("Turkish F", "0001041f", "bdefhijpqstuvwxy", default="m")
DVORAK = Layout("US Dvorak", "00010409", "")
CZECH = Layout("Czech", "00000405", "vbn")
LAYOUTS = (US, BRITISH, TURKISH_Q, TURKISH_F, DVORAK)


class FakeUser32:
    """The user32 calls behind the hot key, for one or more installed layouts."""

    def __init__(self, *layouts: Layout, taken: bool = False) -> None:
        self.layouts = layouts or (US,)
        self.active = 0
        self.foreground_thread_has_layout = True
        self.taken = taken
        self.registered: dict[int, tuple[int, int]] = {}
        self.messages: list[tuple[int, int]] = []

    def GetForegroundWindow(self) -> int:
        return 100

    def GetWindowThreadProcessId(self, _hwnd: int, _pid: object) -> int:
        return 7

    def GetKeyboardLayout(self, thread: int) -> int:
        if thread and not self.foreground_thread_has_layout:
            return 0  # What Windows answers for a classic console window.
        return (self.active if thread else 0) + 1

    def GetKeyboardLayoutList(self, size: int, buffer: object) -> int:
        for index in range(min(size, len(self.layouts))):
            buffer[index] = index + 1  # type: ignore[index]
        return len(self.layouts)

    def VkKeyScanExW(self, char: str, layout: int) -> int:
        return self.layouts[layout - 1].keys.get(char, ord(char.upper()))

    def MapVirtualKeyExW(self, vk: int, _kind: int, _layout: int) -> int:
        return vk

    def ToUnicodeEx(self, vk, _scan, state, _buffer, _size, flags, layout) -> int:
        assert flags & 0x4, "must not disturb the keyboard state"
        assert state[0x11] & 0x80 and state[0x12] & 0x80, "AltGr is Ctrl+Alt"
        current = self.layouts[layout - 1]
        letters = {current.keys.get(letter, ord(letter.upper())) for letter in current.altgr}
        return 1 if vk in letters else 0

    def RegisterHotKey(self, _hwnd: object, identifier: int, modifiers: int, vk: int) -> int:
        if self.taken:
            return 0
        assert identifier not in self.registered
        self.registered[identifier] = (modifiers, vk)
        return 1

    def UnregisterHotKey(self, _hwnd: object, identifier: int) -> int:
        return 1 if self.registered.pop(identifier, None) else 0

    def PeekMessageW(self, msg: object, _hwnd: object, _first: int, _last: int, _remove: int) -> int:
        if not self.messages:
            return 0
        msg._obj.message, msg._obj.wParam = self.messages.pop(0)  # type: ignore[attr-defined]
        return 1


def _config(tmp_path: Path, shortcut: str = "ctrl+alt+v", topic: str = "https://ntfy.example/topic") -> Config:
    path = tmp_path / "config.toml"
    path.write_text(f'ntfy_topic_url = "{topic}"\n', encoding="utf-8")
    return Config(start_dictation_shortcut=shortcut, ntfy_topic_url=topic, config_path=path)


def _keyboard(user32: FakeUser32) -> WinHotkeys:
    return WinHotkeys(user32=user32, last_error=lambda: 1409)


def _register(config: Config, keyboard: WinHotkeys, send: Mock):
    return hotkey.register_start_dictation(config, backend=keyboard, send=send, spawn=lambda task: task())


@pytest.mark.parametrize(
    ("layout", "shortcut", "expected_vk"),
    [(US, "ctrl+alt+v", VK_V), (TURKISH_Q, "ctrl+alt+i", VK_OEM_7)],
    ids=["US QWERTY v", "Turkish Q i"],
)
def test_registers_the_key_that_types_the_letter_without_repeat(
    tmp_path: Path, layout: Layout, shortcut: str, expected_vk: int
) -> None:
    user32 = FakeUser32(layout)
    _register(_config(tmp_path, shortcut), _keyboard(user32), Mock())
    assert list(user32.registered.values()) == [(MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, expected_vk)]


def test_every_modifier_of_the_shared_format_maps_to_windows(tmp_path: Path) -> None:
    user32 = FakeUser32()
    _register(_config(tmp_path, "cmd+ctrl+alt+shift+b"), _keyboard(user32), Mock())
    ((modifiers, _vk),) = user32.registered.values()
    assert modifiers == MOD_WIN | MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT


def test_layout_without_latin_letters_uses_the_letter_key() -> None:
    user32 = FakeUser32()
    user32.VkKeyScanExW = lambda _char, _layout: -1  # type: ignore[method-assign]
    assert _keyboard(user32).keycode_for("v") == VK_V


def test_the_hot_key_follows_the_focused_windows_layout(tmp_path: Path) -> None:
    user32 = FakeUser32(US, TURKISH_Q)
    registered = _register(_config(tmp_path, "ctrl+shift+i"), _keyboard(user32), Mock())
    assert registered is not None
    assert [vk for _, vk in user32.registered.values()] == [ord("I")]

    user32.active = 1
    registered.refresh()
    assert [vk for _, vk in user32.registered.values()] == [VK_OEM_7]

    user32.foreground_thread_has_layout = False  # A console window must not move the key back.
    registered.refresh()
    assert [vk for _, vk in user32.registered.values()] == [VK_OEM_7]


def test_a_press_sends_speak_now_and_shutdown_releases_the_hot_key(tmp_path: Path) -> None:
    config = _config(tmp_path)
    user32 = FakeUser32()
    keyboard = _keyboard(user32)
    send = Mock(return_value=0)
    registered = _register(config, keyboard, send)
    assert registered is not None
    (identifier,) = user32.registered
    user32.messages = [(0x0113, identifier), (WM_HOTKEY, identifier + 99), (WM_HOTKEY, identifier)]
    stop = threading.Event()

    keyboard.run(stop, stop.set)

    send.assert_called_once_with(["--config", str(config.config_path)])
    registered.close()
    assert user32.registered == {}


def test_press_without_ntfy_topic_logs_hint_without_sending(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config = _config(tmp_path, topic="")
    user32 = FakeUser32()
    keyboard = _keyboard(user32)
    send = Mock(return_value=0)
    with caplog.at_level(logging.WARNING):
        registered = _register(config, keyboard, send)
        assert registered is not None
        (identifier,) = user32.registered
        user32.messages = [(WM_HOTKEY, identifier)]
        stop = threading.Event()
        keyboard.run(stop, stop.set)
        registered.close()
    send.assert_not_called()
    assert caplog.text.count("ntfy_topic_url") == 2


def test_a_taken_shortcut_is_a_warning_not_a_crash(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    keyboard = _keyboard(FakeUser32(taken=True))
    with caplog.at_level(logging.WARNING):
        registered = _register(_config(tmp_path), keyboard, Mock())
        assert registered is not None
        registered.refresh()
        registered.close()
    assert caplog.text.count("not active") == 1
    assert "1409" in caplog.text and "another app" in caplog.text


@pytest.mark.parametrize("layout", LAYOUTS, ids=lambda layout: layout.name)
def test_five_choices_that_type_nothing_with_altgr(layout: Layout) -> None:
    choices = hotkey.windows_choices(_keyboard(FakeUser32(layout)))
    assert len(choices) == 5
    assert choices[0] == (f"ctrl+alt+{layout.default}", f"Ctrl+Alt+{layout.default.upper()}")
    for value, _label in choices:
        shortcut = hotkey.parse_shortcut(value)
        assert value.startswith("ctrl+alt+"), "the Windows key is reserved by Windows"
        assert shortcut.key not in layout.altgr


def test_choices_avoid_altgr_characters_of_every_installed_layout() -> None:
    choices = hotkey.windows_choices(_keyboard(FakeUser32(US, CZECH)))
    assert len(choices) == 5
    assert not {value[-1] for value, _ in choices} & set(CZECH.altgr)


def test_choices_avoid_altgr_dead_keys() -> None:
    user32 = FakeUser32(US)
    user32.ToUnicodeEx = lambda vk, *_args: -1 if vk == VK_V else 0  # type: ignore[method-assign]
    choices = hotkey.windows_choices(_keyboard(user32))
    assert len(choices) == 5
    assert "ctrl+alt+v" not in {value for value, _ in choices}
    assert choices[0] == ("ctrl+alt+b", "Ctrl+Alt+B")


def test_choices_command_on_windows_lists_the_windows_choices(capsys: pytest.CaptureFixture[str]) -> None:
    with patch.object(sys, "platform", "win32"), patch.object(win32, "WinHotkeys", lambda: _keyboard(FakeUser32())):
        assert hotkey.main(["choices"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "ctrl+alt+v\tCtrl+Alt+V"


def test_windows_receiver_registers_serves_and_releases(tmp_path: Path) -> None:
    user32 = FakeUser32()
    keyboard = _keyboard(user32)
    stop = threading.Event()
    served = Mock()
    served.serve_forever.side_effect = lambda: None  # Returning ends the loop.
    seen: list[int] = []
    register = user32.RegisterHotKey
    user32.RegisterHotKey = lambda *args: seen.append(args[3]) or register(*args)  # type: ignore[method-assign]

    with patch.object(sys, "platform", "win32"), patch.object(server, "WinHotkeys", lambda: keyboard):
        server._serve_beside_main_loop(served, _config(tmp_path), stop)

    assert seen == [VK_V]
    assert user32.registered == {}
    served.shutdown.assert_called_once_with()


@pytest.mark.parametrize(
    ("program", "chord"),
    [("WindowsTerminal.exe", (VK_CONTROL, VK_V)), ("mintty.exe", (VK_SHIFT, VK_INSERT))],
)
def test_paste_sends_logical_virtual_keys_without_enter(
    program: str, chord: tuple[int, int]
) -> None:
    desktop = Mock()
    desktop.foreground.return_value = Foreground(rf"C:\Tools\{program}")

    paste_text("merhaba\ndünya", platform="win32", desktop=desktop, sleep=lambda _: None)

    desktop.set_clipboard_text.assert_called_once_with("merhaba dünya")
    desktop.send_chord.assert_called_once_with(chord)
    assert VK_RETURN not in desktop.send_chord.call_args.args[0]


needs_windows = pytest.mark.skipif(sys.platform != "win32", reason="needs the Windows keyboard APIs")


@needs_windows
@pytest.mark.parametrize("layout", LAYOUTS, ids=lambda layout: layout.name)
def test_real_layouts_keep_paste_keys_and_offer_five_choices(layout: Layout) -> None:
    user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
    user32.LoadKeyboardLayoutW.restype = ctypes.c_void_p
    user32.UnloadKeyboardLayout.argtypes = [ctypes.c_void_p]
    keyboard = WinHotkeys()
    before = keyboard._installed_layouts()
    handle = user32.LoadKeyboardLayoutW(layout.klid, 0x80)  # KLF_NOTELLSHELL
    assert handle
    try:
        keyboard._layout = handle
        keyboard._active_layout = lambda: handle  # type: ignore[method-assign]
        assert keyboard.keycode_for("v") == VK_V
        choices = hotkey.windows_choices(keyboard)
        assert len(choices) == 5, choices
        assert choices[0][0] == f"ctrl+alt+{layout.default}", choices
    finally:
        if handle not in before:
            user32.UnloadKeyboardLayout(handle)


@needs_windows
def test_real_hot_key_registers_conflicts_delivers_and_releases() -> None:
    first, second = WinHotkeys(), WinHotkeys()
    keycode = first.keycode_for("j")
    modifiers = hotkey.parse_shortcut("ctrl+alt+shift+j").modifiers
    pressed = threading.Event()
    first.register(keycode, modifiers, pressed.set)
    try:
        with pytest.raises(OSError, match="1409"):
            second.register(keycode, modifiers, pressed.set)
        user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
        assert user32.PostThreadMessageW(kernel32.GetCurrentThreadId(), WM_HOTKEY, 1, 0)
        stop = threading.Event()
        first.run(stop, stop.set)
        assert pressed.is_set()
    finally:
        first.unregister()
    second.register(keycode, modifiers, pressed.set)
    second.unregister()
