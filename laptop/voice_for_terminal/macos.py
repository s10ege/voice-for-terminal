"""Quartz keyboard events sent by the Receiver itself, under its Accessibility grant."""

from __future__ import annotations

import ctypes
from contextlib import ExitStack


_ANSI_V = 9
_COMMAND = 1 << 20
_HID_EVENT_TAP = 0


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
        cg.CGPreflightPostEventAccess.argtypes = []
        cg.CGPreflightPostEventAccess.restype = ctypes.c_bool
        cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
        cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        cg.CGEventSetFlags.restype = None
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        cg.CGEventPost.restype = None
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None

    def can_post_events(self) -> bool:
        """Check each Dictation without prompting. Access can change while the Receiver runs."""
        return self._ax.AXIsProcessTrusted() and self._cg.CGPreflightPostEventAccess()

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
