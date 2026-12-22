"""Quartz keyboard events and focused-window lookup, under the Receiver's Accessibility grant."""

from __future__ import annotations

import ctypes
from collections.abc import Callable, Iterable
from contextlib import ExitStack


_ANSI_V = 9
_COMMAND = 1 << 20
_HID_EVENT_TAP = 0
_UTF8 = 0x08000100
_AX_TIMEOUT_SECONDS = 2.0
_CARBON = "/System/Library/Frameworks/Carbon.framework/Carbon"
_KEYCODES = range(128)
_NO_DEAD_KEYS = 1  # kUCKeyTranslateNoDeadKeysMask
_EVENT_CLASS_KEYBOARD = 0x6B657962  # 'keyb'
_EVENT_HOT_KEY_PRESSED = 5
_HOT_KEY_SIGNATURE = 0x76667420  # 'vft '
_PARAM_DIRECT_OBJECT = 0x2D2D2D2D  # '----'
_TYPE_HOT_KEY_ID = 0x686B6964  # 'hkid'


def _symbol(library: ctypes.CDLL, name: str) -> ctypes.c_void_p:
    return ctypes.c_void_p.in_dll(library, name)


def keycode_for_char(char: str, translators: Iterable[Callable[[int], str]]) -> int | None:
    """The lowest virtual keycode that types `char` unshifted, trying each layout in order."""
    for translate in translators:
        for keycode in _KEYCODES:
            if translate(keycode) == char:
                return keycode
    return None


class MacLayout:
    """Find the key that types a character in the active keyboard layout (Carbon Text Input Sources)."""

    def __init__(self) -> None:
        carbon = self._carbon = ctypes.CDLL(_CARBON)
        cf = self._cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        void_p = ctypes.c_void_p
        for name in ("TISCopyCurrentKeyboardLayoutInputSource", "TISCopyCurrentASCIICapableKeyboardLayoutInputSource"):
            getattr(carbon, name).argtypes = []
            getattr(carbon, name).restype = void_p
        carbon.TISGetInputSourceProperty.argtypes = [void_p, void_p]
        carbon.TISGetInputSourceProperty.restype = void_p
        carbon.LMGetKbdType.argtypes = []
        carbon.LMGetKbdType.restype = ctypes.c_uint8
        carbon.UCKeyTranslate.argtypes = [
            void_p,
            ctypes.c_uint16,
            ctypes.c_uint16,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_uint16),
        ]
        carbon.UCKeyTranslate.restype = ctypes.c_int32
        cf.CFDataGetBytePtr.argtypes = [void_p]
        cf.CFDataGetBytePtr.restype = void_p
        cf.CFRelease.argtypes = [void_p]
        cf.CFRelease.restype = None

    def keycode_for(self, char: str) -> int | None:
        """Look in the current layout, then in the newest ASCII-capable one (for example under Russian)."""
        with ExitStack() as releases:
            translators = []
            for copy in (
                self._carbon.TISCopyCurrentKeyboardLayoutInputSource,
                self._carbon.TISCopyCurrentASCIICapableKeyboardLayoutInputSource,
            ):
                source = copy()
                if not source:
                    continue
                releases.callback(self._cf.CFRelease, source)
                translate = self._translator(source)
                if translate:
                    translators.append(translate)
            return keycode_for_char(char, translators)

    def _translator(self, source: int) -> Callable[[int], str] | None:
        data = self._carbon.TISGetInputSourceProperty(source, _symbol(self._carbon, "kTISPropertyUnicodeKeyLayoutData").value)
        layout = data and self._cf.CFDataGetBytePtr(data)
        if not layout:
            return None
        keyboard_type = self._carbon.LMGetKbdType()

        def translate(keycode: int) -> str:
            dead_keys = ctypes.c_uint32(0)
            length = ctypes.c_ulong(0)
            buffer = (ctypes.c_uint16 * 4)()
            status = self._carbon.UCKeyTranslate(
                layout, keycode, 0, 0, keyboard_type, _NO_DEAD_KEYS,
                ctypes.byref(dead_keys), len(buffer), ctypes.byref(length), buffer,
            )
            if status or length.value != 1:
                return ""
            return chr(buffer[0]).lower()

        return translate


class MacHotkeys:
    """Global hot keys for this process (Carbon RegisterEventHotKey), delivered while `pump` runs."""

    def __init__(self, layout: MacLayout | None = None) -> None:
        self.layout = layout or MacLayout()
        carbon = self._carbon = ctypes.CDLL(_CARBON)
        cf = self._cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        void_p = ctypes.c_void_p
        carbon.GetApplicationEventTarget.argtypes = []
        carbon.GetApplicationEventTarget.restype = void_p
        carbon.InstallEventHandler.argtypes = [
            void_p, void_p, ctypes.c_ulong, ctypes.POINTER(_EventTypeSpec), void_p, ctypes.POINTER(void_p)
        ]
        carbon.InstallEventHandler.restype = ctypes.c_int32
        carbon.RegisterEventHotKey.argtypes = [
            ctypes.c_uint32, ctypes.c_uint32, _EventHotKeyID, void_p, ctypes.c_uint32, ctypes.POINTER(void_p)
        ]
        carbon.RegisterEventHotKey.restype = ctypes.c_int32
        carbon.GetEventParameter.argtypes = [
            void_p, ctypes.c_uint32, ctypes.c_uint32, void_p, ctypes.c_ulong, void_p, void_p
        ]
        carbon.GetEventParameter.restype = ctypes.c_int32
        cf.CFRunLoopRunInMode.argtypes = [void_p, ctypes.c_double, ctypes.c_bool]
        cf.CFRunLoopRunInMode.restype = ctypes.c_int32
        self._callbacks: list[Callable[[], None]] = []
        self._handler = _HANDLER(self._on_event)
        self._installed = False

    def keycode_for(self, char: str) -> int | None:
        return self.layout.keycode_for(char)

    def register(self, keycode: int, modifiers: int, callback: Callable[[], None]) -> None:
        """Raise OSError when macOS refuses the key, for example because another app owns it."""
        target = self._carbon.GetApplicationEventTarget()
        if not self._installed:
            spec = _EventTypeSpec(_EVENT_CLASS_KEYBOARD, _EVENT_HOT_KEY_PRESSED)
            ref = ctypes.c_void_p()
            status = self._carbon.InstallEventHandler(
                target, ctypes.cast(self._handler, ctypes.c_void_p), 1, ctypes.byref(spec), None, ctypes.byref(ref))
            if status:
                raise OSError(f"could not listen for hot keys (error {status})")
            self._installed = True
        hot_key = ctypes.c_void_p()
        identifier = _EventHotKeyID(_HOT_KEY_SIGNATURE, len(self._callbacks) + 1)
        status = self._carbon.RegisterEventHotKey(keycode, modifiers, identifier, target, 0, ctypes.byref(hot_key))
        if status:
            raise OSError(f"macOS refused the key (error {status}); it may belong to another app")
        self._callbacks.append(callback)

    def pump(self, seconds: float) -> None:
        """Run the main run loop so pressed hot keys reach their callbacks."""
        self._cf.CFRunLoopRunInMode(_symbol(self._cf, "kCFRunLoopDefaultMode").value, seconds, False)

    def _on_event(self, _call: int, event: int, _data: int) -> int:
        identifier = _EventHotKeyID()
        status = self._carbon.GetEventParameter(
            event, _PARAM_DIRECT_OBJECT, _TYPE_HOT_KEY_ID, None, ctypes.sizeof(identifier), None,
            ctypes.byref(identifier),
        )
        if not status and 1 <= identifier.id <= len(self._callbacks):
            self._callbacks[identifier.id - 1]()
        return 0


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)


class MacKeyboard:
    """Load the system frameworks only when pasting on macOS."""

    def __init__(self, layout: MacLayout | None = None) -> None:
        self._layout = layout or MacLayout()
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
        # Quartz takes a physical key, so press the one that types "v" in the current layout.
        keycode = self._layout.keycode_for("v") or _ANSI_V
        # Prepare both events before posting either so a failed allocation cannot leave V down.
        with ExitStack() as releases:
            events = []
            for down in (True, False):
                event = self._cg.CGEventCreateKeyboardEvent(None, keycode, down)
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
