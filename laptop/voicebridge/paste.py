"""Wayland text paste helpers that never press Enter."""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from typing import Callable


OMARCHY_PASTE_CMD = "omarchy-clipboard-paste-text"
_OMARCHY_FLAG_TOKENS = frozenset(
    {"--universal", "--shift-insert", "--copy-only", "--history-index"}
)
_CLIPBOARD_SETTLE_SECONDS = 0.15
_PASTE_TIMEOUT_SECONDS = 5.0


class PasteError(RuntimeError):
    """Raised when pasting text into the focused window fails."""


def sanitize_for_paste(text: str) -> str:
    """Normalize whitespace and strip newlines so paste never presses Enter."""
    return re.sub(r"[\r\n]+", " ", text).strip()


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
) -> str:
    """Paste text into the currently focused Wayland window without pressing Enter.

    Prefers `omarchy-clipboard-paste-text --universal` when available (which sends
    Ctrl+Shift+V to terminals and Ctrl+V elsewhere). Falls back to copying UTF-8 text
    with `wl-copy` and triggering Shift+Insert via `wtype`.
    """
    cleaned = sanitize_for_paste(text)
    if not cleaned:
        return "noop"

    backend = select_paste_backend(which)
    if backend == "omarchy" and cleaned in _OMARCHY_FLAG_TOKENS:
        if which("wl-copy") and which("wtype"):
            backend = "wayland"

    if backend == "omarchy":
        omarchy_bin = which(OMARCHY_PASTE_CMD)
        assert omarchy_bin is not None
        try:
            run(
                [omarchy_bin, "--universal", cleaned],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_PASTE_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise PasteError(f"omarchy universal paste failed: {exc}") from exc
        return "omarchy"

    if backend == "wayland":
        wl_copy_bin = which("wl-copy")
        wtype_bin = which("wtype")
        assert wl_copy_bin is not None and wtype_bin is not None
        try:
            # wl-copy forks a background process holding the Wayland selection;
            # DEVNULL prevents it from inheriting open pipes and blocking.
            run(
                [wl_copy_bin],
                input=cleaned.encode("utf-8"),
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_PASTE_TIMEOUT_SECONDS,
            )
            sleep(_CLIPBOARD_SETTLE_SECONDS)
            run(
                [wtype_bin, "-M", "shift", "-k", "Insert", "-m", "shift"],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_PASTE_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise PasteError(f"wl-copy + wtype paste failed: {exc}") from exc
        return "wayland"

    raise PasteError(
        "No supported paste tool found on PATH "
        f"(expected {OMARCHY_PASTE_CMD} or wl-copy + wtype)"
    )
