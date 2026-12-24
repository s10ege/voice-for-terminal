"""Start-Dictation shortcut: its choices, its config format and its registration.

`start_dictation_shortcut` in config.toml is modifiers and one letter (a-z) joined by "+",
for example "cmd+ctrl+v". Modifiers are cmd (the Windows key on Windows), ctrl, alt (option), shift and,
on Linux only, super; the key is named by the character it types, so it follows the keyboard layout.
An empty value means no shortcut.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from voice_for_terminal import notify
from voice_for_terminal.config import Config, ConfigError, load_config


logger = logging.getLogger(__name__)

# Carbon modifier masks: cmdKey, shiftKey, optionKey, controlKey.
_MODIFIERS = {"cmd": 1 << 8, "shift": 1 << 9, "alt": 1 << 11, "ctrl": 1 << 12}
# Linux compositors only; not a Carbon mask.
_SUPER = 1 << 0

DEFAULT_SHORTCUT = "cmd+ctrl+v"
# Cmd+Ctrl with letters macOS leaves free: no Ctrl+Option (the VoiceOver modifier), no Cmd+Ctrl with
# D (Look Up), F (full screen), Q (lock screen) or Space (emoji), and no dead keys on any layout.
SHORTCUT_CHOICES = (
    (DEFAULT_SHORTCUT, "Cmd+Ctrl+V"),
    ("cmd+ctrl+b", "Cmd+Ctrl+B"),
    ("cmd+ctrl+j", "Cmd+Ctrl+J"),
    ("cmd+ctrl+u", "Cmd+Ctrl+U"),
    ("cmd+ctrl+y", "Cmd+Ctrl+Y"),
)
# Windows keeps the Windows key for itself, so its choices are Ctrl+Alt with letters from this list, in
# order of preference. It is long because Turkish F alone types with AltGr on V, B, J, Y, H and U.
_WINDOWS_LETTERS = "vbjymnkhguzrlcoa"


@dataclass(frozen=True)
class Shortcut:
    modifiers: int
    key: str


def parse_shortcut(text: str, *, platform: str = sys.platform) -> Shortcut:
    *names, key = (part.strip().lower() for part in text.split("+"))
    modifiers = 0
    for name in names:
        if name == "super":
            if platform != "linux":
                raise ConfigError(f"start_dictation_shortcut {text!r}: super is for Linux only; use cmd or ctrl")
            modifiers |= _SUPER
            continue
        if name not in _MODIFIERS:
            raise ConfigError(f"start_dictation_shortcut {text!r}: unknown modifier {name!r}")
        modifiers |= _MODIFIERS[name]
    if len(key) != 1 or not (key.isascii() and key.isalpha()):
        raise ConfigError(f"start_dictation_shortcut {text!r}: the key must be one letter (a-z)")
    if not modifiers & (_MODIFIERS["cmd"] | _MODIFIERS["ctrl"] | _MODIFIERS["alt"] | _SUPER):
        raise ConfigError(f"start_dictation_shortcut {text!r}: use at least one of cmd, ctrl, alt or super")
    return Shortcut(modifiers, key)


class KeyLookup(Protocol):
    def keycode_for(self, char: str, *, command: bool = False) -> int | None: ...


class HotkeyBackend(KeyLookup, Protocol):
    def register(self, keycode: int, modifiers: int, callback: Callable[[], None]) -> None: ...
    def unregister(self) -> None: ...


class StartDictationHotkey:
    """The configured shortcut; `refresh` keeps it on the right key when the keyboard layout changes."""

    def __init__(self, backend: HotkeyBackend, config: Config, callback: Callable[[], None]) -> None:
        self._backend = backend
        self._text = config.start_dictation_shortcut.strip()
        self._path = config.config_path
        self._shortcut = parse_shortcut(self._text)
        self._callback = callback
        self._keycode = self._find_keycode()
        self._register()

    def refresh(self) -> None:
        keycode = self._find_keycode()
        if keycode != self._keycode:
            self._backend.unregister()
            self._keycode = keycode
            self._register()

    def close(self) -> None:
        self._backend.unregister()

    def _find_keycode(self) -> int | None:
        return _keycode_for(self._backend, self._shortcut)

    def _register(self) -> None:
        try:
            if self._keycode is None:
                raise OSError(f"no key types {self._shortcut.key!r} on this keyboard layout")
            self._backend.register(self._keycode, self._shortcut.modifiers, self._callback)
        except OSError as exc:
            logger.warning(_NOT_ACTIVE, self._text, exc, self._path)
        else:
            logger.info("Start-Dictation shortcut %s is active", self._text)


def _keycode_for(lookup: KeyLookup, shortcut: Shortcut) -> int | None:
    return lookup.keycode_for(shortcut.key, command=bool(shortcut.modifiers & _MODIFIERS["cmd"]))


class AltGrLookup(Protocol):
    def types_with_altgr(self, char: str) -> bool: ...


def windows_choices(keyboard: AltGrLookup) -> list[tuple[str, str]]:
    """Five Ctrl+Alt shortcuts, leaving out letters that Ctrl+Alt (AltGr) types a character with."""
    safe = [letter for letter in _WINDOWS_LETTERS if not keyboard.types_with_altgr(letter)]
    return [(f"ctrl+alt+{letter}", f"Ctrl+Alt+{letter.upper()}") for letter in safe[:5]]


def _thread(task: Callable[[], None]) -> None:
    threading.Thread(target=task, name="start-dictation", daemon=True).start()


def register_start_dictation(
    config: Config,
    *,
    backend: HotkeyBackend | None = None,
    send: Callable[[list[str]], int] = notify.main,
    load: Callable[..., Config] = load_config,
    spawn: Callable[[Callable[[], None]], None] = _thread,
    platform: str = sys.platform,
) -> StartDictationHotkey | None:
    """Register the configured shortcut for this process. Never raises: a problem is logged."""
    text = config.start_dictation_shortcut.strip()
    if not text:
        return None
    path = config.config_path
    if platform == "win32" and not config.ntfy_topic_url.strip():
        # Windows gives a hot key to one program only, and other programs use Ctrl+Alt+V too.
        logger.warning(_NOT_TAKEN, text, path)
        return None

    def press() -> None:
        # Read the file again so a topic added since startup works without a restart.
        try:
            topic = load(path).ntfy_topic_url.strip()
        except ConfigError as exc:
            logger.warning("Start-Dictation shortcut pressed, but the config cannot be read: %s", exc)
            return
        if not topic:
            logger.warning(_NO_TOPIC, text, path)
            return
        if send(["--config", str(path)]):
            logger.warning("Start-Dictation shortcut pressed, but the 'speak now' notification failed (see above)")
        else:
            logger.info("Start-Dictation shortcut pressed: sent 'speak now'")

    try:
        if backend is None:
            from voice_for_terminal.macos import MacHotkeys

            backend = MacHotkeys()
        hotkey = StartDictationHotkey(backend, config, lambda: spawn(press))
    except (ConfigError, OSError) as exc:
        logger.warning(_NOT_ACTIVE, text, exc, path)
        return None
    if not config.ntfy_topic_url.strip():
        logger.warning(_NO_TOPIC, text, path)
    return hotkey


_NOT_ACTIVE = (
    "Start-Dictation shortcut %s is not active: %s. Set another "
    "`start_dictation_shortcut` in %s, then restart the Receiver."
)
_NOT_TAKEN = (
    "Start-Dictation shortcut %s is not active: set `ntfy_topic_url` to your ntfy topic URL in %s "
    "(for example \"https://ntfy.sh/replace-with-unguessable-topic\"), then restart the Receiver."
)
_NO_TOPIC = (
    "Start-Dictation shortcut %s needs `ntfy_topic_url`: set it to your ntfy topic URL in %s "
    "(for example \"https://ntfy.sh/replace-with-unguessable-topic\"); the shortcut does nothing until then."
)


def main(argv: list[str] | None = None) -> int:
    """`python -m voice_for_terminal.hotkey choices`: one `value<TAB>label` line per choice for the installers."""
    if argv is None:
        argv = sys.argv[1:]
    if argv != ["choices"]:
        print("usage: python -m voice_for_terminal.hotkey choices", file=sys.stderr)
        return 2
    if sys.platform == "win32":
        from voice_for_terminal.win32 import WinHotkeys

        for value, label in windows_choices(WinHotkeys()):
            print(f"{value}\t{label}")
        return 0
    layout = None
    if sys.platform == "darwin":
        try:
            from voice_for_terminal.macos import MacLayout

            layout = MacLayout()
        except OSError:
            pass
    for value, label in SHORTCUT_CHOICES:
        # Offer only shortcuts whose key exists on the active layout.
        if layout is None or _keycode_for(layout, parse_shortcut(value)) is not None:
            print(f"{value}\t{label}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
