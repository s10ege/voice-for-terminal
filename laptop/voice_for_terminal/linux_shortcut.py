"""Linux side of the Start-Dictation shortcut, used by install.sh: layout, choices and Hyprland keys.

Compositors own global shortcuts on Wayland, so nothing here registers one: install.sh writes
the keys into the compositor config, where they run `voice-for-terminal-notify`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

from voice_for_terminal.config import ConfigError
from voice_for_terminal.hotkey import parse_shortcut


# The first is the default. Omarchy's own bindings leave all of these free.
SHORTCUT_CHOICES = (
    ("super+shift+v", "Super+Shift+V"),
    ("super+alt+v", "Super+Alt+V"),
    ("super+shift+j", "Super+Shift+J"),
    ("super+shift+u", "Super+Shift+U"),
    ("super+shift+h", "Super+Shift+H"),
)

# XKB layouts whose letter keys do not type Latin letters, so a bind by letter never fires.
_NON_LATIN = frozenset(
    "af am ara bd bg bt by eg et ge gn gr il in iq ir kg kh kz la lk ma mk mm mn mv my np pk rs ru sy th tj ua uz".split()
)
# Cyrillic and Arabic variants of the other layouts, such as "us rus", "me cyrillic" and "dz ar".
_NON_LATIN_VARIANT = re.compile(r"cyr|^rus?(_|$)|^ar$")
# XKB keycode of each letter's position on a US keyboard.
_US_KEYCODES = {
    letter: first + offset
    for first, row in ((24, "qwertyuiop"), (38, "asdfghjkl"), (52, "zxcvbnm"))
    for offset, letter in enumerate(row)
}


def _output(command: list[str]) -> str:
    try:
        return subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=True
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _hyprland_layout() -> tuple[str, str]:
    try:
        keyboards = json.loads(_output(["hyprctl", "devices", "-j"]))["keyboards"]
        keyboard = next((k for k in keyboards if k.get("main")), keyboards[0])
        return str(keyboard.get("layout", "")), str(keyboard.get("variant", ""))
    except (ValueError, LookupError, TypeError, AttributeError):
        return "", ""


def _localectl_layout() -> tuple[str, str]:
    fields = {}
    for line in _output(["localectl", "status"]).splitlines():
        name, _, value = line.partition(":")
        fields[name.strip()] = value.strip()
    layout = fields.get("X11 Layout", "")
    return ("", "") if layout in ("(unset)", "n/a") else (layout, fields.get("X11 Variant", ""))


def _xkb_env_layout() -> tuple[str, str]:
    return os.environ.get("XKB_DEFAULT_LAYOUT", ""), os.environ.get("XKB_DEFAULT_VARIANT", "")


def detect_layout() -> tuple[str, str]:
    """The first active layout and its variant; both empty when unknown."""
    for source in (
        _hyprland_layout,
        _xkb_env_layout,
        _localectl_layout,
    ):
        layout, variant = source()
        # Compositors match binds against the first layout of a list such as "us,ru".
        first = layout.split(",")[0].strip()
        if first:
            return first, variant.split(",")[0].strip()
    return "", ""


def _types_latin(layout: str, variant: str) -> bool:
    if layout in _NON_LATIN:
        return "latin" in variant or "eng" in variant
    return not _NON_LATIN_VARIANT.search(variant)


def hyprland_keys(text: str, layout: str, variant: str) -> tuple[list[str], str]:
    """Hyprland modifier names and key for a configured shortcut."""
    shortcut = parse_shortcut(text, platform="linux")
    names = [part.strip().upper() for part in text.split("+")][:-1]
    if "CMD" in names:
        raise ConfigError(f"start_dictation_shortcut {text!r}: cmd is for macOS; use super on Linux")
    key = shortcut.key.upper() if _types_latin(layout, variant) else f"code:{_US_KEYCODES[shortcut.key]}"
    return names, key


def main(argv: list[str] | None = None) -> int:
    """`choices`, `layout`, or `keys SHORTCUT`, which prints "MODIFIERS<TAB>KEY<TAB>LABEL"."""
    if argv is None:
        argv = sys.argv[1:]
    if argv == ["choices"]:
        for value, label in SHORTCUT_CHOICES:
            print(f"{value}\t{label}")
    elif argv == ["layout"]:
        print(" ".join(detect_layout()).strip())
    elif len(argv) == 2 and argv[0] == "keys":
        try:
            names, key = hyprland_keys(argv[1], *detect_layout())
        except ConfigError as exc:
            print(exc, file=sys.stderr)
            return 1
        label = "+".join(part.strip().capitalize() for part in argv[1].split("+"))
        if key.startswith("code:"):
            label += f" (keycode {key.removeprefix('code:')} on your layout)"
        print(f"{' '.join(names)}\t{key}\t{label}")
    else:
        print("usage: python -m voice_for_terminal.linux_shortcut choices|layout|keys SHORTCUT", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
