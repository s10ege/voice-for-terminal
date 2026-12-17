"""Tests for pasting a Transcript on Windows: clipboard first, then Ctrl+V or Shift+Insert."""

from __future__ import annotations

import ctypes
import sys
from typing import Sequence

import pytest

from voice_for_terminal import win32
from voice_for_terminal.paste import PasteError, paste_text
from voice_for_terminal.win32 import VK_CONTROL, VK_INSERT, VK_SHIFT, VK_V, Foreground

VK_RETURN = 0x0D
WINDOWS_TERMINAL = Foreground(0x101, r"C:\Program Files\WindowsApps\Microsoft.WindowsTerminal\wt.exe")
MINTTY = Foreground(0x202, r"C:\Program Files\Git\usr\bin\MINTTY.EXE")


class FakeDesktop:
    """Records what a paste does, in order, with no real clipboard or keyboard."""

    def __init__(self, *foregrounds: Foreground, clipboard_error: OSError | None = None) -> None:
        self.foregrounds = list(foregrounds)
        self.clipboard_error = clipboard_error
        self.actions: list[tuple[str, object]] = []
        self.clipboard: str | None = None

    def foreground(self) -> Foreground:
        current = self.foregrounds.pop(0) if len(self.foregrounds) > 1 else self.foregrounds[0]
        self.actions.append(("foreground", current))
        return current

    def set_clipboard_text(self, text: str) -> None:
        if self.clipboard_error:
            raise self.clipboard_error
        self.clipboard = text
        self.actions.append(("clipboard", text))

    def send_chord(self, keys: Sequence[int]) -> None:
        self.actions.append(("chord", tuple(keys)))

    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.actions if kind != "foreground"]


def paste_on_windows(text: str, desktop: FakeDesktop) -> str:
    return paste_text(text, platform="win32", desktop=desktop)


def test_windows_paste_copies_then_sends_ctrl_v() -> None:
    desktop = FakeDesktop(WINDOWS_TERMINAL)

    assert paste_on_windows("Merhaba dünya", desktop) == "windows"

    assert desktop.kinds() == ["clipboard", "chord"]
    assert desktop.actions[1] == ("clipboard", "Merhaba dünya")
    assert desktop.actions[-1] == ("chord", (VK_CONTROL, VK_V))


def test_windows_paste_uses_shift_insert_for_mintty() -> None:
    desktop = FakeDesktop(MINTTY)

    paste_on_windows("git status", desktop)

    assert desktop.kinds() == ["clipboard", "chord"]
    assert desktop.actions[-1] == ("chord", (VK_SHIFT, VK_INSERT))


def test_windows_paste_defaults_to_ctrl_v_when_the_program_is_unknown() -> None:
    desktop = FakeDesktop(Foreground(0x303, ""))

    paste_on_windows("hello", desktop)

    assert desktop.actions[-1] == ("chord", (VK_CONTROL, VK_V))


def test_windows_paste_never_sends_enter_or_newlines() -> None:
    desktop = FakeDesktop(WINDOWS_TERMINAL)

    paste_on_windows("first line\r\nsecond line\n\nthird\n", desktop)

    assert desktop.clipboard == "first line second line third"
    assert "\n" not in desktop.clipboard and "\r" not in desktop.clipboard
    chords = [keys for kind, keys in desktop.actions if kind == "chord"]
    assert chords == [(VK_CONTROL, VK_V)]
    assert all(VK_RETURN not in keys for keys in chords)


def test_windows_paste_of_silence_touches_nothing() -> None:
    desktop = FakeDesktop(WINDOWS_TERMINAL)

    assert paste_on_windows(" \r\n\t ", desktop) == "noop"

    assert desktop.actions == []


def test_windows_paste_without_a_focused_window_pastes_nothing() -> None:
    desktop = FakeDesktop(Foreground(0, ""))

    with pytest.raises(PasteError, match="no window has focus"):
        paste_on_windows("hello", desktop)

    assert desktop.kinds() == []


def test_windows_paste_cancels_when_focus_moves_during_the_copy() -> None:
    desktop = FakeDesktop(WINDOWS_TERMINAL, MINTTY)

    with pytest.raises(PasteError, match="focus moved"):
        paste_on_windows("hello", desktop)

    assert "chord" not in desktop.kinds()


def test_windows_paste_reports_a_clipboard_failure_and_sends_no_keys() -> None:
    desktop = FakeDesktop(WINDOWS_TERMINAL, clipboard_error=win32.Win32Error("clipboard busy"))

    with pytest.raises(PasteError, match="clipboard busy"):
        paste_on_windows("hello", desktop)

    assert "chord" not in desktop.kinds()


def test_windows_paste_reports_a_keystroke_failure() -> None:
    class BlockedDesktop(FakeDesktop):
        def send_chord(self, keys: Sequence[int]) -> None:
            raise win32.Win32Error("SendInput sent 0 of 4 key events")

    with pytest.raises(PasteError, match="SendInput sent 0 of 4"):
        paste_on_windows("hello", BlockedDesktop(WINDOWS_TERMINAL))


def test_key_events_press_in_order_and_release_in_reverse() -> None:
    assert win32._key_events((VK_CONTROL, VK_V)) == [
        (VK_CONTROL, 0),
        (VK_V, 0),
        (VK_V, win32._KEYEVENTF_KEYUP),
        (VK_CONTROL, win32._KEYEVENTF_KEYUP),
    ]


def test_key_events_mark_insert_as_an_extended_key() -> None:
    events = win32._key_events((VK_SHIFT, VK_INSERT))

    extended = win32._KEYEVENTF_EXTENDEDKEY
    assert (VK_INSERT, extended) in events
    assert (VK_INSERT, extended | win32._KEYEVENTF_KEYUP) in events
    assert (VK_SHIFT, 0) in events


@pytest.mark.skipif(sys.platform != "win32", reason="C long is 4 bytes only on Windows")
def test_input_struct_matches_the_size_windows_expects() -> None:
    # SendInput fails outright when cbSize is wrong: 40 bytes on 64-bit Windows, 28 on 32-bit.
    assert ctypes.sizeof(win32._INPUT) == (40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)


@pytest.mark.skipif(sys.platform != "win32", reason="needs the Windows clipboard")
def test_real_clipboard_holds_the_transcript_after_the_copy() -> None:
    text = "Merhaba dünya 🎙 hello"
    win32.Win32Desktop().set_clipboard_text(text)

    assert _read_clipboard() == text


@pytest.mark.skipif(sys.platform != "win32", reason="needs the Windows desktop")
def test_real_foreground_lookup_names_a_program() -> None:
    # A CI runner may have no focused window; the lookup must still answer without raising.
    focused = win32.Win32Desktop().foreground()

    assert focused.handle == 0 or isinstance(focused.exe, str)


def _read_clipboard() -> str:
    user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    assert user32.OpenClipboard(None)
    try:
        handle = user32.GetClipboardData(win32._CF_UNICODETEXT)
        pointer = kernel32.GlobalLock(handle)
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()
