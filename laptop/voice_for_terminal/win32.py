"""Win32 clipboard, window, process and keystroke calls used to paste and find the active project.

Importable on every OS so the struct layouts can be tested anywhere; the DLLs are
only loaded when `Win32Desktop` is created, which needs Windows.
"""

from __future__ import annotations

import ctypes
import ntpath
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Sequence

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_INSERT = 0x2D
VK_V = 0x56

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_INPUT_KEYBOARD = 1
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_HWND_MESSAGE = -3
_EXTENDED_KEYS = {VK_INSERT}
_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_CLIPBOARD_OPEN_ATTEMPTS = 10
_CLIPBOARD_RETRY_SECONDS = 0.02


class Win32Error(OSError):
    """Raised when a Win32 call needed for pasting fails."""


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUTUNION(ctypes.Union):
    # SendInput rejects a cbSize that differs from the real INPUT size, and the
    # mouse member is the largest, so it has to be in the union.
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


@dataclass(frozen=True)
class Foreground:
    """The focused window's program path ("" when no window has focus or it is unknown)."""

    exe: str

    @property
    def exe_name(self) -> str:
        return ntpath.basename(self.exe).lower()


def _key_events(keys: Sequence[int]) -> list[tuple[int, int]]:
    """(virtual key, flags) for pressing `keys` in order, then releasing them in reverse."""
    presses = [(vk, _KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_KEYS else 0) for vk in keys]
    releases = [(vk, flags | _KEYEVENTF_KEYUP) for vk, flags in reversed(presses)]
    return presses + releases


class Win32Desktop:
    """The real Windows desktop; one instance may be shared by every request thread."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        # Private DLL handles keep the argtypes below from leaking into other users of ctypes.windll.
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        self._sleep = sleep
        void_p, bool_t, uint = ctypes.c_void_p, wintypes.BOOL, wintypes.UINT
        user32, kernel32 = self._user32, self._kernel32
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            void_p, void_p, void_p, void_p,
        ]  # fmt: skip
        user32.CreateWindowExW.restype = void_p
        user32.DestroyWindow.argtypes = [void_p]
        user32.DestroyWindow.restype = bool_t
        user32.OpenClipboard.argtypes = [void_p]
        user32.OpenClipboard.restype = bool_t
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = bool_t
        user32.SetClipboardData.argtypes = [uint, void_p]
        user32.SetClipboardData.restype = void_p
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = bool_t
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = void_p
        user32.GetWindowThreadProcessId.argtypes = [void_p, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowTextLengthW.argtypes = [void_p]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [void_p, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.SendInput.argtypes = [uint, ctypes.POINTER(_INPUT), ctypes.c_int]
        user32.SendInput.restype = uint
        kernel32.GlobalAlloc.argtypes = [uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = void_p
        kernel32.GlobalLock.argtypes = [void_p]
        kernel32.GlobalLock.restype = void_p
        kernel32.GlobalUnlock.argtypes = [void_p]
        kernel32.GlobalUnlock.restype = bool_t
        kernel32.GlobalFree.argtypes = [void_p]
        kernel32.GlobalFree.restype = void_p
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, bool_t, wintypes.DWORD]
        kernel32.OpenProcess.restype = void_p
        kernel32.QueryFullProcessImageNameW.argtypes = [
            void_p, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]  # fmt: skip
        kernel32.QueryFullProcessImageNameW.restype = bool_t
        kernel32.CloseHandle.argtypes = [void_p]
        kernel32.CloseHandle.restype = bool_t
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = void_p
        for walk in (kernel32.Process32FirstW, kernel32.Process32NextW):
            walk.argtypes = [void_p, ctypes.POINTER(_PROCESSENTRY32W)]
            walk.restype = bool_t

    def _last_error(self, what: str) -> Win32Error:
        code = ctypes.get_last_error()
        return Win32Error(f"{what} failed (Windows error {code})")

    def set_clipboard_text(self, text: str) -> None:
        """Replace the clipboard with `text` as Unicode text that stays after pasting."""
        data = (text + "\0").encode("utf-16-le", errors="replace")
        # OpenClipboard(NULL) followed by EmptyClipboard leaves no owner and
        # SetClipboardData then fails, so own the clipboard through a hidden window.
        owner = self._user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, _HWND_MESSAGE, None, None, None)
        if not owner:
            raise self._last_error("creating the clipboard window")
        try:
            self._open_clipboard(owner)
            try:
                if not self._user32.EmptyClipboard():
                    raise self._last_error("emptying the clipboard")
                self._store_unicode(data)
            finally:
                self._user32.CloseClipboard()
        finally:
            self._user32.DestroyWindow(owner)

    def _open_clipboard(self, owner: int) -> None:
        # Another program may hold the clipboard for a moment.
        for attempt in range(_CLIPBOARD_OPEN_ATTEMPTS):
            if self._user32.OpenClipboard(owner):
                return
            if attempt < _CLIPBOARD_OPEN_ATTEMPTS - 1:
                self._sleep(_CLIPBOARD_RETRY_SECONDS)
        raise self._last_error("opening the clipboard (another program is holding it)")

    def _store_unicode(self, data: bytes) -> None:
        handle = self._kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        if not handle:
            raise self._last_error("allocating clipboard memory")
        locked = self._kernel32.GlobalLock(handle)
        if not locked:
            error = self._last_error("locking clipboard memory")
            self._kernel32.GlobalFree(handle)
            raise error
        ctypes.memmove(locked, data, len(data))
        self._kernel32.GlobalUnlock(handle)
        if not self._user32.SetClipboardData(_CF_UNICODETEXT, handle):
            error = self._last_error("setting the clipboard text")
            self._kernel32.GlobalFree(handle)  # the clipboard only owns the memory once this succeeds
            raise error

    def foreground(self) -> Foreground:
        hwnd = self._user32.GetForegroundWindow()
        if not hwnd:
            return Foreground("")
        pid = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        process = self._kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not process:
            return Foreground("")
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            if not self._kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
                return Foreground("")
            return Foreground(buffer.value)
        finally:
            self._kernel32.CloseHandle(process)

    def foreground_window(self) -> tuple[str, int] | None:
        """The focused window's title and process id."""
        hwnd = self._user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        title = ctypes.create_unicode_buffer(self._user32.GetWindowTextLengthW(hwnd) + 1)
        self._user32.GetWindowTextW(hwnd, title, len(title))
        return title.value, pid.value

    def processes(self) -> dict[int, tuple[int, str]]:
        """Parent process id and program name of every process."""
        snapshot = self._kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if snapshot == _INVALID_HANDLE_VALUE:
            raise self._last_error("listing processes")
        try:
            table: dict[int, tuple[int, str]] = {}
            entry = _PROCESSENTRY32W(dwSize=ctypes.sizeof(_PROCESSENTRY32W))
            more = self._kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                table[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
                more = self._kernel32.Process32NextW(snapshot, ctypes.byref(entry))
            return table
        finally:
            self._kernel32.CloseHandle(snapshot)

    def send_chord(self, keys: Sequence[int]) -> None:
        """Press `keys` together and release them, as one uninterruptible SendInput call."""
        events = _key_events(keys)
        inputs = (_INPUT * len(events))()
        for slot, (vk, flags) in zip(inputs, events):
            slot.type = _INPUT_KEYBOARD
            slot.u.ki = _KEYBDINPUT(wVk=vk, dwFlags=flags)
        sent = self._user32.SendInput(len(events), inputs, ctypes.sizeof(_INPUT))
        if sent != len(events):
            code = ctypes.get_last_error()
            raise Win32Error(
                f"SendInput sent {sent} of {len(events)} key events (Windows error {code}); "
                "a focused window running as administrator cannot receive keystrokes from the Receiver"
            )
