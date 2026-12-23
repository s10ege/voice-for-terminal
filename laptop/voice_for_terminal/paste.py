"""Text paste helpers for Wayland, macOS and Windows that never press Enter."""

from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable, Protocol, Sequence

from voice_for_terminal.macos import MacKeyboard
from voice_for_terminal.win32 import VK_CONTROL, VK_INSERT, VK_SHIFT, VK_V, Foreground, Win32Desktop


OMARCHY_PASTE_CMD = "omarchy-clipboard-paste-text"
_CLIPBOARD_SETTLE_SECONDS = 0.15
_PASTE_TIMEOUT_SECONDS = 5.0
_PRIMARY_CHECK_TIMEOUT_SECONDS = 1.0
# C0 with tab, DEL, C1, and the Unicode line and paragraph separators. A run of them becomes one space.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")

# Most Windows apps and terminals paste with Ctrl+V. mintty (Git Bash), PuTTY, KiTTY,
# Alacritty and WezTerm do not by default, but all five paste with Shift+Insert.
_CTRL_V = (VK_CONTROL, VK_V)
_SHIFT_INSERT = (VK_SHIFT, VK_INSERT)
_SHIFT_INSERT_PROGRAMS = {
    "mintty.exe",
    "putty.exe",
    "kitty.exe",
    "alacritty.exe",
    "wezterm-gui.exe",
}
# Requests run on separate threads, and two pastes must not interleave clipboard and keys.
_paste_lock = threading.Lock()


class WindowsDesktop(Protocol):
    def set_clipboard_text(self, text: str) -> None: ...
    def foreground(self) -> Foreground: ...
    def send_chord(self, keys: Sequence[int]) -> None: ...


class PasteError(RuntimeError):
    """Raised when pasting text into the focused window fails."""


class Paster(Protocol):
    def __call__(self, text: str, *, before_paste: Callable[[], None]) -> str: ...


def _failure_reason(exc: OSError | subprocess.SubprocessError) -> str:
    """Say why a paste failed without the command's arguments, which may hold the Transcript.

    str() of a CalledProcessError or TimeoutExpired repeats the whole command. Raise the
    PasteError `from None` as well, so that a logged traceback does not print it either.
    """
    if isinstance(exc, subprocess.CalledProcessError):
        return f"{os.path.basename(exc.cmd[0])}: exit code {exc.returncode}"
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"{os.path.basename(exc.cmd[0])}: no answer within {exc.timeout:g} seconds"
    if isinstance(exc, OSError):
        # Our own OSErrors carry only a message. For a command that cannot start, filename is the program.
        reason = exc.strerror or str(exc)
        return f"{os.path.basename(exc.filename)}: {reason}" if exc.filename else reason
    return type(exc).__name__


def sanitize_for_paste(text: str) -> str:
    """Turn control characters, line breaks included, into spaces so paste never presses Enter."""
    return _CONTROL_CHARACTERS.sub(" ", text).strip()


def select_paste_backend(which: Callable[[str], str | None] = shutil.which) -> str:
    """Choose the best available paste backend on the current system."""
    if which(OMARCHY_PASTE_CMD):
        return "omarchy"
    if which("wl-copy") and which("wtype"):
        return "wayland"
    return "none"


def paste_text(
    text: str,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., object] = subprocess.run,
    sleep: Callable[[float], None] = time.sleep,
    platform: str = sys.platform,
    desktop: WindowsDesktop | None = None,
    keyboard: MacKeyboard | None = None,
    before_paste: Callable[[], None] = lambda: None,
) -> str:
    """Paste text into the currently focused window without pressing Enter.

    On macOS, copies the text to the clipboard and sends Cmd+V via Quartz.
    On Windows, copies the text to the clipboard and sends Ctrl+V (Shift+Insert for
    mintty, PuTTY, KiTTY, Alacritty and WezTerm). Otherwise assumes Wayland: prefers
    `omarchy-clipboard-paste-text --universal` when available (which sends Ctrl+Shift+V
    to terminals and Ctrl+V elsewhere), and falls back to copying UTF-8 text into both
    the clipboard and primary selections with `wl-copy` and triggering Shift+Insert via
    `wtype`. Without `wtype`, or when the desktop has no primary selection, it copies the
    text and raises PasteError.
    """
    cleaned = sanitize_for_paste(text)
    if not cleaned:
        return "noop"

    with _paste_lock:
        before_paste()
        backend = _paste_cleaned(
            cleaned,
            which=which,
            run=run,
            sleep=sleep,
            platform=platform,
            desktop=desktop,
            keyboard=keyboard,
            before_paste=before_paste,
        )
        # The focused app reads the clipboard only after it handles the keystroke, so keep
        # the lock briefly or the next paste could replace this Transcript first.
        sleep(_CLIPBOARD_SETTLE_SECONDS)
        return backend


def _primary_selection_is_off(wl_paste_bin: str | None, run: Callable[..., object]) -> bool:
    """True when the desktop offers programs no primary selection, which Shift+Insert reads in many terminals.

    wl-copy does not fail then. WAYLAND_DEBUG makes wl-paste list what the desktop offers; not knowing means False.
    """
    if wl_paste_bin is None:
        return False
    try:
        listed = run(
            [wl_paste_bin, "--primary", "--list-types"],
            env={**os.environ, "WAYLAND_DEBUG": "1"},
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=_PRIMARY_CHECK_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    offered = getattr(listed, "stderr", None) or b""
    return b"wl_registry" in offered and b"primary_selection_device_manager" not in offered


def _paste_cleaned(
    cleaned: str,
    *,
    which: Callable[[str], str | None],
    run: Callable[..., object],
    sleep: Callable[[float], None],
    platform: str,
    desktop: WindowsDesktop | None,
    keyboard: MacKeyboard | None,
    before_paste: Callable[[], None],
) -> str:
    """Copy the Transcript and send the paste keystroke; the caller holds `_paste_lock`."""
    if platform == "win32":
        return _paste_windows(cleaned, desktop or _real_desktop(), before_paste)
    if platform == "darwin":
        return _paste_macos(cleaned, run, keyboard, before_paste)

    backend = select_paste_backend(which)

    if backend == "omarchy":
        omarchy_bin = which(OMARCHY_PASTE_CMD)
        assert omarchy_bin is not None
        try:
            before_paste()
            run(
                [omarchy_bin, "--universal", cleaned],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_PASTE_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise PasteError(f"omarchy universal paste failed: {_failure_reason(exc)}") from None
        return "omarchy"

    wl_copy_bin = which("wl-copy")
    wtype_bin = which("wtype")
    if wl_copy_bin is not None:
        try:
            # wl-copy forks a background process holding the Wayland selection;
            # DEVNULL prevents it from inheriting open pipes and blocking.
            # Without a type, wl-copy guesses one, and terminals ignore a text that is not offered as text.
            for selection_args in ([], ["--primary"]):
                run(
                    [wl_copy_bin, *selection_args, "--type", "text/plain"],
                    input=cleaned.encode("utf-8"),
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=_PASTE_TIMEOUT_SECONDS,
                )
            if wtype_bin is None:
                raise PasteError("wtype is missing. The Transcript is on the clipboard and can be pasted by hand.")
            if _primary_selection_is_off(which("wl-paste"), run):
                raise PasteError(
                    "the desktop's primary selection is off, and many terminals paste from it. "
                    "The Transcript is on the clipboard and can be pasted by hand."
                )
            sleep(_CLIPBOARD_SETTLE_SECONDS)
            before_paste()
            run(
                [wtype_bin, "-M", "shift", "-k", "Insert", "-m", "shift"],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_PASTE_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise PasteError(f"wl-copy + wtype paste failed: {_failure_reason(exc)}") from None
        return "wayland"

    raise PasteError(
        "No supported paste tool found on PATH "
        f"(expected {OMARCHY_PASTE_CMD} or wl-copy + wtype)"
    )


@functools.cache
def _real_keyboard() -> MacKeyboard:
    return MacKeyboard()


def _accessibility_target() -> str:
    """Name what macOS grants access to: framework builds of Python run as their Python.app."""
    app = os.path.join(os.path.realpath(sys.base_prefix), "Resources", "Python.app")
    return app if os.path.isdir(app) else os.path.realpath(sys.executable)


def _paste_macos(
    cleaned: str, run: Callable[..., object], keyboard: MacKeyboard | None, before_paste: Callable[[], None]
) -> str:
    try:
        # A LaunchAgent may have no locale. Make pbcopy interpret stdin as UTF-8.
        run(
            ["/usr/bin/pbcopy"],
            input=cleaned.encode("utf-8"),
            env={**os.environ, "LC_ALL": "en_US.UTF-8"},
            check=True,
            timeout=_PASTE_TIMEOUT_SECONDS,
        )
        keyboard = keyboard or _real_keyboard()
        if not keyboard.can_post_events():
            keyboard.request_access_once()
            raise PasteError(
                "macOS paste blocked. The Transcript is on the clipboard and can be pasted by hand. "
                "In System Settings > Privacy & Security > Accessibility, "
                f"switch on the Receiver's Python ({_accessibility_target()}), "
                'or add it with "+" if it is not listed, then dictate again. '
                "Restart the Receiver if pasting is still blocked."
            )
        before_paste()
        keyboard.send_cmd_v()
    except (OSError, subprocess.SubprocessError) as exc:
        raise PasteError(f"macOS paste failed: {_failure_reason(exc)}") from None
    return "macos"


@functools.cache
def _real_desktop() -> WindowsDesktop:
    return Win32Desktop()


def _paste_windows(cleaned: str, desktop: WindowsDesktop, before_paste: Callable[[], None]) -> str:
    """Put the Transcript on the clipboard and paste it into the focused window.

    The Transcript stays on the clipboard so it can be pasted again by hand.
    """
    try:
        desktop.set_clipboard_text(cleaned)
        focused = desktop.foreground()
        chord = _SHIFT_INSERT if focused.exe_name in _SHIFT_INSERT_PROGRAMS else _CTRL_V
        before_paste()
        desktop.send_chord(chord)
    except OSError as exc:
        raise PasteError(f"Windows paste failed: {_failure_reason(exc)}") from None
    return "windows"
