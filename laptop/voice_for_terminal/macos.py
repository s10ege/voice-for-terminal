"""Quartz keyboard events and focused-window lookup, under the Receiver's Accessibility grant."""

from __future__ import annotations

import ctypes
import functools
import queue
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from contextlib import ExitStack
from typing import Any, TypeVar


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
_COMMAND_KEY_STATE = 1  # (cmdKey >> 8) & 0xFF, as UCKeyTranslate takes it
_LOOP_SECONDS = 0.1
_MAIN_THREAD_TIMEOUT_SECONDS = 2.0

_T = TypeVar("_T")
_main_tasks: queue.SimpleQueue[tuple[Future[Any], Callable[[], Any]]] = queue.SimpleQueue()


def _symbol(library: ctypes.CDLL, name: str) -> ctypes.c_void_p:
    return ctypes.c_void_p.in_dll(library, name)


def on_main_thread(task: Callable[[], _T]) -> _T:
    """Run `task` on the main thread, which must be in `MacMainLoop.run` when called from another one."""
    if threading.current_thread() is threading.main_thread():
        return task()
    future: Future[_T] = Future()
    _main_tasks.put((future, task))
    try:
        return future.result(timeout=_MAIN_THREAD_TIMEOUT_SECONDS)
    except TimeoutError:
        future.cancel()
        raise OSError("the Receiver's main thread did not answer in time") from None


def _run_main_tasks() -> None:
    while not _main_tasks.empty():
        future, task = _main_tasks.get()
        if not future.set_running_or_notify_cancel():
            continue
        try:
            future.set_result(task())
        except Exception as exc:
            future.set_exception(exc)


def keycode_for_char(char: str, translators: Iterable[Callable[[int], str]]) -> int | None:
    """The lowest virtual keycode that types `char`, trying each translator in order."""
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

    def keycode_for(self, char: str, *, command: bool = False) -> int | None:
        """Look in the current layout, then in the newest ASCII-capable one (for example under Russian).

        `command` prefers what each key types while Cmd is held, which differs on layouts such as
        Dvorak - QWERTY Command. macOS allows these lookups only on the main thread.
        """
        return on_main_thread(lambda: self._find_keycode(char, command))

    def _find_keycode(self, char: str, command: bool) -> int | None:
        states = (_COMMAND_KEY_STATE, 0) if command else (0,)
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
                translators.extend(self._translators(source, states))
            return keycode_for_char(char, translators)

    def _translators(self, source: int, states: Iterable[int]) -> list[Callable[[int], str]]:
        data = self._carbon.TISGetInputSourceProperty(source, _symbol(self._carbon, "kTISPropertyUnicodeKeyLayoutData").value)
        layout = data and self._cf.CFDataGetBytePtr(data)
        if not layout:
            return []
        keyboard_type = self._carbon.LMGetKbdType()

        def translate(state: int, keycode: int) -> str:
            dead_keys = ctypes.c_uint32(0)
            length = ctypes.c_ulong(0)
            buffer = (ctypes.c_uint16 * 4)()
            status = self._carbon.UCKeyTranslate(
                layout, keycode, 0, state, keyboard_type, _NO_DEAD_KEYS,
                ctypes.byref(dead_keys), len(buffer), ctypes.byref(length), buffer,
            )
            if status or length.value != 1:
                return ""
            return chr(buffer[0]).lower()

        return [functools.partial(translate, state) for state in states]


class MacMainLoop:
    """Serve the main thread: Carbon events, keyboard-layout changes and `on_main_thread` tasks."""

    def __init__(self) -> None:
        carbon = self._carbon = ctypes.CDLL(_CARBON)
        void_p = ctypes.c_void_p
        carbon.ReceiveNextEvent.argtypes = [
            ctypes.c_ulong, void_p, ctypes.c_double, ctypes.c_ubyte, ctypes.POINTER(void_p)
        ]
        carbon.ReceiveNextEvent.restype = ctypes.c_int32
        carbon.GetEventDispatcherTarget.argtypes = []
        carbon.GetEventDispatcherTarget.restype = void_p
        carbon.SendEventToEventTarget.argtypes = [void_p, void_p]
        carbon.SendEventToEventTarget.restype = ctypes.c_int32
        carbon.ReleaseEvent.argtypes = [void_p]
        carbon.ReleaseEvent.restype = None

    def run(self, stop: threading.Event, refresh: Callable[[], None] | None = None) -> None:
        """Call from the main thread; `refresh` runs on every pass until `stop` is set."""
        while not stop.is_set():
            self._dispatch_next_event()
            _run_main_tasks()
            if refresh:
                refresh()

    def _dispatch_next_event(self) -> None:
        event = ctypes.c_void_p()
        if self._carbon.ReceiveNextEvent(0, None, _LOOP_SECONDS, True, ctypes.byref(event)):
            return
        self._carbon.SendEventToEventTarget(event, self._carbon.GetEventDispatcherTarget())
        self._carbon.ReleaseEvent(event)


class MacHotkeys:
    """One global hot key for this process (Carbon RegisterEventHotKey), delivered by `MacMainLoop`."""

    def __init__(self, layout: MacLayout | None = None) -> None:
        self.layout = layout or MacLayout()
        carbon = self._carbon = ctypes.CDLL(_CARBON)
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
        carbon.UnregisterEventHotKey.argtypes = [void_p]
        carbon.UnregisterEventHotKey.restype = ctypes.c_int32
        self._callback: Callable[[], None] | None = None
        self._hot_key: ctypes.c_void_p | None = None
        self._handler = _HANDLER(self._on_event)
        self._installed = False

    def keycode_for(self, char: str, *, command: bool = False) -> int | None:
        return self.layout.keycode_for(char, command=command)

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
        identifier = _EventHotKeyID(_HOT_KEY_SIGNATURE, 1)
        status = self._carbon.RegisterEventHotKey(keycode, modifiers, identifier, target, 0, ctypes.byref(hot_key))
        if status:
            raise OSError(f"macOS refused the key (error {status}); it may belong to another app")
        self._hot_key = hot_key
        self._callback = callback

    def unregister(self) -> None:
        """Release the hot key, if one is registered."""
        if self._hot_key is not None:
            self._carbon.UnregisterEventHotKey(self._hot_key)
            self._hot_key = None
            self._callback = None

    def _on_event(self, _call: int, _event: int, _data: int) -> int:
        if self._callback:
            self._callback()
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
        keycode = self._layout.keycode_for("v", command=True)
        if keycode is None:
            raise OSError("no key types 'v' on this keyboard layout; the Transcript is on the clipboard")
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
