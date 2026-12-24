"""Win32 clipboard, window, process and keystroke calls used to paste and find the active project,
and the global Start-Dictation hot key.

Importable on every OS so the struct layouts can be tested anywhere; the DLLs are
only loaded when `Win32Desktop` or `WinHotkeys` is created, which needs Windows.
"""

from __future__ import annotations

import ctypes
import ntpath
import threading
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
_ERROR_ACCESS_DENIED = 5
_GENERIC_READ = 0x80000000
_FILE_SHARE_READ_WRITE = 0x3
_OPEN_EXISTING = 3
_ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200

# hotkey.parse_shortcut's modifier masks (cmd, shift, alt, ctrl) to RegisterHotKey's MOD_WIN,
# MOD_SHIFT, MOD_ALT and MOD_CONTROL.
_HOTKEY_MODIFIERS = {1 << 8: 0x8, 1 << 9: 0x4, 1 << 11: 0x1, 1 << 12: 0x2}
_MOD_NOREPEAT = 0x4000
_WM_HOTKEY = 0x0312
_PM_REMOVE = 0x0001
_HOTKEY_ID = 1
# ToUnicodeEx: leave the keyboard's dead-key state alone (Windows 10 1607 and newer).
_TO_UNICODE_KEEP_STATE = 0x4
_MESSAGE_WAIT_SECONDS = 0.05

_CLIPBOARD_OPEN_ATTEMPTS = 10
_CLIPBOARD_RETRY_SECONDS = 0.02


class Win32Error(OSError):
    """Raised when a Win32 call fails."""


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
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = uint
        user32.PostMessageW.argtypes = [void_p, uint, void_p, void_p]
        user32.PostMessageW.restype = bool_t
        user32.GetClassNameW.argtypes = [void_p, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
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
        kernel32.SetConsoleCtrlHandler.argtypes = [void_p, bool_t]
        kernel32.SetConsoleCtrlHandler.restype = bool_t
        kernel32.AttachConsole.argtypes = [wintypes.DWORD]
        kernel32.AttachConsole.restype = bool_t
        kernel32.FreeConsole.argtypes = []
        kernel32.FreeConsole.restype = bool_t
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, void_p, wintypes.DWORD, wintypes.DWORD, void_p,
        ]  # fmt: skip
        kernel32.CreateFileW.restype = void_p
        kernel32.GetConsoleMode.argtypes = [void_p, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetConsoleMode.restype = bool_t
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

    def _has_more_rights(self, hwnd: int) -> bool:
        """Whether Windows keeps the Receiver's input from this window, for example one run as administrator.

        SendInput can report success there. A posted message is refused by the same rule, but with an error;
        this one has a name of its own, so a window that does get it ignores it.
        """
        message = self._user32.RegisterWindowMessageW("voice-for-terminal-check")
        return not self._user32.PostMessageW(hwnd, message, 0, 0) and ctypes.get_last_error() == _ERROR_ACCESS_DENIED

    def _is_classic_console(self, hwnd: int) -> bool:
        name = ctypes.create_unicode_buffer(256)
        self._user32.GetClassNameW(hwnd, name, len(name))
        return name.value == "ConsoleWindowClass"

    def _console_passes_keys_on(self, pid: int) -> bool:
        """Whether the classic console of this program hands Ctrl+V and Shift+Insert on instead of pasting.

        It does so in virtual terminal input mode. False when the mode cannot be read.
        """
        # Ctrl+C in a console reaches every attached program, and would stop the Receiver.
        self._kernel32.SetConsoleCtrlHandler(None, True)
        try:
            if not self._kernel32.AttachConsole(pid):
                return False
            try:
                console = self._kernel32.CreateFileW(
                    "CONIN$", _GENERIC_READ, _FILE_SHARE_READ_WRITE, None, _OPEN_EXISTING, 0, None
                )
                mode = wintypes.DWORD()
                self._kernel32.GetConsoleMode(console, ctypes.byref(mode))
                self._kernel32.CloseHandle(console)
                return bool(mode.value & _ENABLE_VIRTUAL_TERMINAL_INPUT)
            finally:
                self._kernel32.FreeConsole()
        finally:
            self._kernel32.SetConsoleCtrlHandler(None, False)

    def send_chord(self, keys: Sequence[int]) -> None:
        """Press `keys` together and release them, as one uninterruptible SendInput call."""
        hwnd = self._user32.GetForegroundWindow()
        if hwnd and self._has_more_rights(hwnd):
            raise Win32Error(
                "the focused window runs as administrator and cannot receive keystrokes from the Receiver"
            )
        if hwnd and self._is_classic_console(hwnd):
            pid = wintypes.DWORD()
            self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if self._console_passes_keys_on(pid.value):
                raise Win32Error(
                    "the program in this console window reads the paste keys itself, as WSL does; "
                    "right-click in the window to paste"
                )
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


class WinHotkeys:
    """One global hot key for this process (user32 RegisterHotKey), without a window or admin rights.

    Windows ties a hot key to the thread that registers it: register, `run` and unregister on one thread.
    """

    def __init__(self, user32: object = None, last_error: Callable[[], int] | None = None) -> None:
        self._user32 = user32 or _hotkey_user32()
        self._last_error = last_error or ctypes.get_last_error  # type: ignore[attr-defined]
        self._callback: Callable[[], None] | None = None
        self._layout = self._user32.GetKeyboardLayout(0)

    def keycode_for(self, char: str, *, command: bool = False) -> int:
        """The virtual key that types `char` in the focused window's keyboard layout."""
        return self._virtual_key(char, self._active_layout())

    def types_with_altgr(self, char: str) -> bool:
        """Whether any installed layout types something with AltGr, which is Ctrl+Alt, and `char`'s key."""
        state = (ctypes.c_ubyte * 256)()
        for vk in (VK_CONTROL, 0x12, 0xA2, 0xA5):  # Ctrl, Alt, left Ctrl, right Alt
            state[vk] = 0x80
        buffer = ctypes.create_unicode_buffer(8)
        for layout in self._installed_layouts():
            vk = self._virtual_key(char, layout)
            scan = self._user32.MapVirtualKeyExW(vk, 0, layout)
            # Nonzero means a character or, when negative, a dead key.
            if self._user32.ToUnicodeEx(vk, scan, state, buffer, len(buffer), _TO_UNICODE_KEEP_STATE, layout):
                return True
        return False

    def register(self, keycode: int, modifiers: int, callback: Callable[[], None]) -> None:
        """Raise OSError when Windows refuses the key, for example because another app owns it."""
        flags = _MOD_NOREPEAT
        for mask, flag in _HOTKEY_MODIFIERS.items():
            if modifiers & mask:
                flags |= flag
        if not self._user32.RegisterHotKey(None, _HOTKEY_ID, flags, keycode):
            raise Win32Error(
                f"Windows refused the key (error {self._last_error()}); it may belong to another app"
            )
        self._callback = callback

    def unregister(self) -> None:
        """Release the hot key, if one is registered."""
        if self._callback is not None:
            self._user32.UnregisterHotKey(None, _HOTKEY_ID)
            self._callback = None

    def run(self, stop: threading.Event, refresh: Callable[[], None] | None = None) -> None:
        """Deliver presses until `stop` is set; `refresh` runs on every pass."""
        message = wintypes.MSG()
        while not stop.is_set():
            while self._user32.PeekMessageW(ctypes.byref(message), None, 0, 0, _PM_REMOVE):
                if message.message == _WM_HOTKEY and message.wParam == _HOTKEY_ID and self._callback:
                    self._callback()
            if refresh:
                refresh()
            stop.wait(_MESSAGE_WAIT_SECONDS)

    def _virtual_key(self, char: str, layout: int) -> int:
        scan = self._user32.VkKeyScanExW(char, layout)
        # A layout that types no such letter (Cyrillic, Greek) still gives its keys the letter codes.
        if scan == -1 or scan >> 8:
            return ord(char.upper())
        return scan & 0xFF

    def _active_layout(self) -> int:
        window = self._user32.GetForegroundWindow()
        thread = self._user32.GetWindowThreadProcessId(window, None) if window else 0
        # A console window reports no layout, so keep the last one seen.
        self._layout = (self._user32.GetKeyboardLayout(thread) if thread else 0) or self._layout
        return self._layout

    def _installed_layouts(self) -> list[int]:
        layouts = (ctypes.c_void_p * 64)()
        count = self._user32.GetKeyboardLayoutList(len(layouts), layouts)
        return list(layouts[:count])


def _hotkey_user32() -> object:
    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    void_p, bool_t, uint = ctypes.c_void_p, wintypes.BOOL, wintypes.UINT
    signatures = {
        "GetForegroundWindow": ([], void_p),
        "GetWindowThreadProcessId": ([void_p, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
        "GetKeyboardLayout": ([wintypes.DWORD], void_p),
        "GetKeyboardLayoutList": ([ctypes.c_int, ctypes.POINTER(void_p)], ctypes.c_int),
        "VkKeyScanExW": ([wintypes.WCHAR, void_p], wintypes.SHORT),
        "MapVirtualKeyExW": ([uint, uint, void_p], uint),
        "ToUnicodeEx": (
            [uint, uint, ctypes.POINTER(ctypes.c_ubyte), wintypes.LPWSTR, ctypes.c_int, uint, void_p],
            ctypes.c_int,
        ),
        "RegisterHotKey": ([void_p, ctypes.c_int, uint, uint], bool_t),
        "UnregisterHotKey": ([void_p, ctypes.c_int], bool_t),
        "PeekMessageW": ([ctypes.POINTER(wintypes.MSG), void_p, uint, uint, uint], bool_t),
    }
    for name, (argtypes, restype) in signatures.items():
        function = getattr(user32, name)
        function.argtypes = argtypes
        function.restype = restype
    return user32
