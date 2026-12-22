"""Quartz keyboard events and focused-window lookup, under the Receiver's Accessibility grant."""

from __future__ import annotations

import ctypes
from contextlib import ExitStack


_ANSI_V = 9
_COMMAND = 1 << 20
_HID_EVENT_TAP = 0
_UTF8 = 0x08000100
_AX_TIMEOUT_SECONDS = 2.0


def _symbol(library: ctypes.CDLL, name: str) -> ctypes.c_void_p:
    return ctypes.c_void_p.in_dll(library, name)


class MacKeyboard:
    """Load the system frameworks only when pasting on macOS."""

    def __init__(self) -> None:
        ax = self._ax = ctypes.CDLL(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
        )
        cg = self._cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf = self._cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        ax.AXIsProcessTrusted.argtypes = []
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        ax.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
        ax.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
        cg.CGPreflightPostEventAccess.argtypes = []
        cg.CGPreflightPostEventAccess.restype = ctypes.c_bool
        cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
        cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        cg.CGEventSetFlags.restype = None
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        cg.CGEventPost.restype = None
        cf.CFDictionaryCreate.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_ssize_t,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        cf.CFDictionaryCreate.restype = ctypes.c_void_p
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None
        self._access_requested = False

    def can_post_events(self) -> bool:
        """Check each Dictation without prompting. Access can change while the Receiver runs."""
        return self._ax.AXIsProcessTrusted() and self._cg.CGPreflightPostEventAccess()

    def request_access_once(self) -> None:
        """Have macOS list this process under Accessibility and prompt, once per Receiver run."""
        if self._access_requested:
            return
        options = self._cf.CFDictionaryCreate(
            None,
            ctypes.pointer(_symbol(self._ax, "kAXTrustedCheckOptionPrompt")),
            ctypes.pointer(_symbol(self._cf, "kCFBooleanTrue")),
            1,
            ctypes.byref(_symbol(self._cf, "kCFTypeDictionaryKeyCallBacks")),
            ctypes.byref(_symbol(self._cf, "kCFTypeDictionaryValueCallBacks")),
        )
        if not options:
            raise OSError("could not create the Accessibility request")
        self._access_requested = True
        self._ax.AXIsProcessTrustedWithOptions(options)
        self._cf.CFRelease(options)

    def send_cmd_v(self) -> None:
        # Prepare both events before posting either so a failed allocation cannot leave V down.
        with ExitStack() as releases:
            events = []
            for down in (True, False):
                event = self._cg.CGEventCreateKeyboardEvent(None, _ANSI_V, down)
                if not event:
                    raise OSError("could not create a Quartz Cmd+V event")
                releases.callback(self._cf.CFRelease, event)
                self._cg.CGEventSetFlags(event, _COMMAND)
                events.append(event)
            for event in events:
                self._cg.CGEventPost(_HID_EVENT_TAP, event)


class MacAccessibility:
    """Load the system frameworks only when looking up the focused window on macOS."""

    def __init__(self) -> None:
        ax = self._ax = ctypes.CDLL(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
        )
        cf = self._cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        void_p = ctypes.c_void_p
        ax.AXIsProcessTrusted.argtypes = []
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        ax.AXUIElementCreateSystemWide.argtypes = []
        ax.AXUIElementCreateSystemWide.restype = void_p
        ax.AXUIElementSetMessagingTimeout.argtypes = [void_p, ctypes.c_float]
        ax.AXUIElementSetMessagingTimeout.restype = ctypes.c_int32
        ax.AXUIElementCopyAttributeValue.argtypes = [void_p, void_p, ctypes.POINTER(void_p)]
        ax.AXUIElementCopyAttributeValue.restype = ctypes.c_int32
        ax.AXUIElementGetPid.argtypes = [void_p, ctypes.POINTER(ctypes.c_int)]
        ax.AXUIElementGetPid.restype = ctypes.c_int32
        cf.CFStringCreateWithCString.argtypes = [void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringCreateWithCString.restype = void_p
        cf.CFStringGetLength.argtypes = [void_p]
        cf.CFStringGetLength.restype = ctypes.c_ssize_t
        cf.CFStringGetMaximumSizeForEncoding.argtypes = [ctypes.c_ssize_t, ctypes.c_uint32]
        cf.CFStringGetMaximumSizeForEncoding.restype = ctypes.c_ssize_t
        cf.CFStringGetCString.argtypes = [void_p, ctypes.c_char_p, ctypes.c_ssize_t, ctypes.c_uint32]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [void_p]
        cf.CFRelease.restype = None

    def focused_window(self) -> tuple[str, int] | None:
        """Title and process id of the frontmost app's focused window; never prompts for access."""
        if not self._ax.AXIsProcessTrusted():
            return None
        with ExitStack() as releases:
            system = self._ax.AXUIElementCreateSystemWide()
            if not system:
                return None
            releases.callback(self._cf.CFRelease, system)
            self._ax.AXUIElementSetMessagingTimeout(system, _AX_TIMEOUT_SECONDS)
            app = self._copy_attribute(system, b"AXFocusedApplication", releases)
            window = app and self._copy_attribute(app, b"AXFocusedWindow", releases)
            title = window and self._copy_attribute(window, b"AXTitle", releases)
            pid = ctypes.c_int()
            if not title or self._ax.AXUIElementGetPid(app, ctypes.byref(pid)):
                return None
            size = self._cf.CFStringGetMaximumSizeForEncoding(self._cf.CFStringGetLength(title), _UTF8) + 1
            buffer = ctypes.create_string_buffer(size)
            if not self._cf.CFStringGetCString(title, buffer, size, _UTF8):
                return None
            return buffer.value.decode("utf-8"), pid.value

    def _copy_attribute(self, element: int, name: bytes, releases: ExitStack) -> int | None:
        attribute = self._cf.CFStringCreateWithCString(None, name, _UTF8)
        if not attribute:
            return None
        releases.callback(self._cf.CFRelease, attribute)
        value = ctypes.c_void_p()
        if self._ax.AXUIElementCopyAttributeValue(element, attribute, ctypes.byref(value)) or not value.value:
            return None
        releases.callback(self._cf.CFRelease, value.value)
        return value.value
