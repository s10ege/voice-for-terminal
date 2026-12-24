"""Tests for pasting a Transcript on Windows: clipboard first, then Ctrl+V or Shift+Insert."""

from __future__ import annotations

import ctypes
import ntpath
import subprocess
import sys
import time
from pathlib import Path
from typing import Sequence

import pytest

from voice_for_terminal import win32
from voice_for_terminal.paste import PasteError, paste_text
from voice_for_terminal.win32 import Foreground

# Published Win32 values (WinUser.h virtual-key codes and SendInput flags), kept
# independent of the code under test so a wrong constant there fails these tests.
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_INSERT = 0x2D
VK_V = 0x56
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
CF_UNICODETEXT = 13
ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200

WINDOWS_TERMINAL = Foreground(r"C:\Program Files\WindowsApps\Microsoft.WindowsTerminal\wt.exe")
MINTTY = Foreground(r"C:\Program Files\Git\usr\bin\MINTTY.EXE")


class FakeDesktop:
    """Records what a paste does, in order, with no real clipboard or keyboard."""

    def __init__(self, focused: Foreground, clipboard_error: OSError | None = None) -> None:
        self.focused = focused
        self.clipboard_error = clipboard_error
        self.actions: list[tuple[str, object]] = []
        self.clipboard: str | None = None

    def foreground(self) -> Foreground:
        self.actions.append(("foreground", self.focused))
        return self.focused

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
    return paste_text(text, platform="win32", desktop=desktop, sleep=lambda _: None)


def test_windows_paste_copies_then_sends_ctrl_v() -> None:
    desktop = FakeDesktop(WINDOWS_TERMINAL)

    assert paste_on_windows("Merhaba dünya", desktop) == "windows"

    assert desktop.kinds() == ["clipboard", "chord"]
    assert desktop.actions[0] == ("clipboard", "Merhaba dünya")
    assert desktop.actions[-1] == ("chord", (VK_CONTROL, VK_V))


@pytest.mark.parametrize(
    "focused",
    [
        MINTTY,
        Foreground(r"C:\Program Files\PuTTY\putty.exe"),
        Foreground(r"C:\Tools\KiTTY\kitty.exe"),
        Foreground(r"C:\Program Files\Alacritty\alacritty.exe"),
        Foreground(r"C:\Program Files\WezTerm\wezterm-gui.exe"),
    ],
    ids=["mintty", "putty", "kitty", "alacritty", "wezterm"],
)
def test_windows_paste_uses_shift_insert_for_terminals_without_ctrl_v(focused: Foreground) -> None:
    desktop = FakeDesktop(focused)

    paste_on_windows("git status", desktop)

    assert desktop.kinds() == ["clipboard", "chord"]
    assert desktop.actions[-1] == ("chord", (VK_SHIFT, VK_INSERT))


def test_windows_paste_defaults_to_ctrl_v_when_the_program_is_unknown() -> None:
    desktop = FakeDesktop(Foreground(""))

    paste_on_windows("hello", desktop)

    assert desktop.kinds() == ["clipboard", "chord"]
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


class FakeWindowsCalls:
    """The user32 and kernel32 calls behind a keystroke, for one focused window."""

    def __init__(
        self, *, refuses: bool = False, window_class: str = "", input_mode: int = 0, attachable: bool = True
    ) -> None:
        self.refuses = refuses
        self.window_class = window_class
        self.input_mode = input_mode
        self.attachable = attachable
        self.attached: list[int] = []
        self.sent = 0

    def GetForegroundWindow(self) -> int:
        return 100

    def PostMessageW(self, _hwnd: int, _message: int, _wparam: int, _lparam: int) -> int:
        return 0 if self.refuses else 1

    def RegisterWindowMessageW(self, _name: str) -> int:
        return 0xC123

    def GetClassNameW(self, _hwnd: int, buffer: ctypes.Array, _size: int) -> int:
        buffer.value = self.window_class
        return len(self.window_class)

    def GetWindowThreadProcessId(self, _hwnd: int, pid: object) -> int:
        pid._obj.value = 42  # type: ignore[attr-defined]
        return 7

    def SendInput(self, count: int, _inputs: object, _size: int) -> int:
        self.sent += count
        return count  # What Windows can also answer when no key arrives.

    def SetConsoleCtrlHandler(self, _handler: None, _ignore: bool) -> int:
        return 1

    def AttachConsole(self, pid: int) -> int:
        if self.attachable:
            self.attached.append(pid)
        return self.attachable

    def FreeConsole(self) -> int:
        self.attached.pop()
        return 1

    def CreateFileW(self, name: str, *_args: object) -> int:
        assert name == "CONIN$" and self.attached == [42]
        return 5

    def GetConsoleMode(self, _handle: int, mode: object) -> int:
        mode._obj.value = self.input_mode  # type: ignore[attr-defined]
        return 1

    def CloseHandle(self, _handle: int) -> int:
        return 1


def desktop_with(calls: FakeWindowsCalls, monkeypatch: pytest.MonkeyPatch) -> win32.Win32Desktop:
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)  # ERROR_ACCESS_DENIED
    desktop = object.__new__(win32.Win32Desktop)
    desktop._user32 = desktop._kernel32 = calls
    return desktop


def test_an_administrator_window_gets_no_keys_and_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = FakeWindowsCalls(refuses=True)

    with pytest.raises(win32.Win32Error, match="administrator"):
        desktop_with(calls, monkeypatch).send_chord((VK_CONTROL, VK_V))

    assert calls.sent == 0


def test_a_normal_window_gets_the_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = FakeWindowsCalls()

    desktop_with(calls, monkeypatch).send_chord((VK_CONTROL, VK_V))

    assert calls.sent == 4


def test_a_console_program_that_reads_every_key_itself_gets_none(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = FakeWindowsCalls(window_class="ConsoleWindowClass", input_mode=0x1F7 | ENABLE_VIRTUAL_TERMINAL_INPUT)

    with pytest.raises(win32.Win32Error, match="right-click"):
        desktop_with(calls, monkeypatch).send_chord((VK_CONTROL, VK_V))

    assert calls.sent == 0
    assert calls.attached == [], "the Receiver must leave the console again"


@pytest.mark.parametrize("attachable", [True, False])
def test_a_console_that_pastes_itself_or_cannot_be_read_gets_the_keys(
    monkeypatch: pytest.MonkeyPatch, attachable: bool
) -> None:
    calls = FakeWindowsCalls(window_class="ConsoleWindowClass", input_mode=0x1F7, attachable=attachable)

    desktop_with(calls, monkeypatch).send_chord((VK_CONTROL, VK_V))

    assert calls.sent == 4
    assert calls.attached == []


def test_key_events_press_in_order_and_release_in_reverse() -> None:
    assert win32._key_events((VK_CONTROL, VK_V)) == [
        (VK_CONTROL, 0),
        (VK_V, 0),
        (VK_V, KEYEVENTF_KEYUP),
        (VK_CONTROL, KEYEVENTF_KEYUP),
    ]


def test_key_events_mark_insert_as_an_extended_key() -> None:
    assert win32._key_events((VK_SHIFT, VK_INSERT)) == [
        (VK_SHIFT, 0),
        (VK_INSERT, KEYEVENTF_EXTENDEDKEY),
        (VK_INSERT, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP),
        (VK_SHIFT, KEYEVENTF_KEYUP),
    ]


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
    # A CI runner may have no focused window, so an empty path is allowed; any path
    # it does return must be an absolute path. Windows does not require the image
    # name to end in .exe (the GitHub runner's agent has no extension).
    focused = win32.Win32Desktop().foreground()

    assert focused.exe == "" or ntpath.isabs(focused.exe)


@pytest.mark.skipif(sys.platform != "win32", reason="needs the Windows desktop")
@pytest.mark.parametrize("lowered", [False, True])
def test_real_windows_refuses_a_message_to_a_window_with_more_rights(lowered: bool) -> None:
    """Any gap in rights counts, so a program with less rights than this one stands in for the Receiver."""
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
    ) as policies:
        if not winreg.QueryValueEx(policies, "EnableLUA")[0]:
            pytest.skip("this Windows does not separate windows by their rights")
    user32 = win32.Win32Desktop()._user32
    window = user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 9, 9, None, None, None, None)
    assert window
    check = (
        "import sys; from voice_for_terminal.win32 import Win32Desktop; "
        "print(Win32Desktop()._has_more_rights(int(sys.argv[1])))"
    )
    command = [sys.executable, "-c", check, str(window)]
    if lowered:
        command = [sys.executable, "-c", RUN_WITH_LESS_RIGHTS, *command]

    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    user32.DestroyWindow(window)

    assert result.stdout.strip() == str(lowered), result.stderr


# Runs a command at low integrity. Another process, because Windows remembers the level user32 was loaded with.
RUN_WITH_LESS_RIGHTS = """
import ctypes, subprocess, sys
from ctypes import wintypes
class Label(ctypes.Structure):
    _fields_ = [("sid", ctypes.c_void_p), ("attributes", wintypes.DWORD)]
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
token, sid = wintypes.HANDLE(), ctypes.c_void_p()
TOKEN_QUERY_AND_ADJUST_DEFAULT, SE_GROUP_INTEGRITY, TOKEN_INTEGRITY_LEVEL = 0x88, 0x20, 25
assert advapi32.OpenProcessToken(wintypes.HANDLE(-1), TOKEN_QUERY_AND_ADJUST_DEFAULT, ctypes.byref(token))
assert advapi32.ConvertStringSidToSidW("S-1-16-4096", ctypes.byref(sid))
label = Label(sid, SE_GROUP_INTEGRITY)
if not advapi32.SetTokenInformation(token, TOKEN_INTEGRITY_LEVEL, ctypes.byref(label), ctypes.sizeof(label)):
    raise ctypes.WinError(ctypes.get_last_error())
result = subprocess.run(sys.argv[1:], capture_output=True, text=True)
print(result.stdout, result.stderr)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="needs a Windows console")
@pytest.mark.parametrize("extra_mode", [0, ENABLE_VIRTUAL_TERMINAL_INPUT])
def test_real_console_of_another_program_tells_who_reads_the_keys(tmp_path: Path, extra_mode: int) -> None:
    ready = tmp_path / "ready"
    program = subprocess.Popen(
        [sys.executable, "-c", CONSOLE_PROGRAM, str(extra_mode), str(ready)],
        creationflags=subprocess.CREATE_NEW_CONSOLE,
    )
    try:
        deadline = time.monotonic() + 30
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        # Without a console of its own, like the Receiver.
        result = subprocess.run(
            [sys.executable, "-c", "import sys; from voice_for_terminal.win32 import Win32Desktop; "
             "print(Win32Desktop()._console_passes_keys_on(int(sys.argv[1])))", ready.read_text()],
            capture_output=True, text=True, timeout=60, creationflags=subprocess.DETACHED_PROCESS,
        )  # fmt: skip
    finally:
        program.kill()
        program.wait()

    assert result.stdout.strip() == str(bool(extra_mode)), result.stderr


# Adds an input mode to its own console, tells its process id and stays open.
CONSOLE_PROGRAM = """
import ctypes, os, sys, time
from ctypes import wintypes
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateFileW.restype = wintypes.HANDLE
console = wintypes.HANDLE(kernel32.CreateFileW("CONIN$", 0xC0000000, 3, None, 3, 0, None))
mode = wintypes.DWORD()
assert kernel32.GetConsoleMode(console, ctypes.byref(mode))
assert kernel32.SetConsoleMode(console, mode.value | int(sys.argv[1]))
with open(sys.argv[2] + ".tmp", "w") as file:
    file.write(str(os.getpid()))
os.replace(sys.argv[2] + ".tmp", sys.argv[2])
time.sleep(60)
"""


def _read_clipboard() -> str:
    user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    assert user32.OpenClipboard(None)
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        pointer = kernel32.GlobalLock(handle)
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()
