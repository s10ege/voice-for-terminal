"""Start-Dictation shortcut: its choices, its config format and the macOS global hot key.

`start_dictation_shortcut` in config.toml is modifiers and one letter or digit joined by "+",
for example "ctrl+alt+v". Modifiers are cmd, ctrl, alt (option) and shift; the key is named by
the character it types, so it follows the keyboard layout. An empty value means no shortcut.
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
_ALIASES = {"command": "cmd", "control": "ctrl", "option": "alt", "opt": "alt"}

DEFAULT_SHORTCUT = "ctrl+alt+v"
# Letters with Ctrl/Option or Cmd+Ctrl that macOS and common apps leave free, and that stay
# plain letters on every layout (no dead keys, no Spotlight Cmd+Space, no Cmd+Shift+V paste-and-match).
SHORTCUT_CHOICES = (
    (DEFAULT_SHORTCUT, "Ctrl+Option+V"),
    ("ctrl+alt+d", "Ctrl+Option+D"),
    ("ctrl+alt+m", "Ctrl+Option+M"),
    ("ctrl+shift+alt+v", "Ctrl+Shift+Option+V"),
    ("cmd+ctrl+v", "Cmd+Ctrl+V"),
)


@dataclass(frozen=True)
class Shortcut:
    modifiers: int
    key: str


def parse_shortcut(text: str) -> Shortcut:
    *names, key = (part.strip().lower() for part in text.split("+"))
    modifiers = 0
    for name in names:
        name = _ALIASES.get(name, name)
        if name not in _MODIFIERS:
            raise ConfigError(f"start_dictation_shortcut {text!r}: unknown modifier {name!r}")
        modifiers |= _MODIFIERS[name]
    if len(key) != 1 or not (key.isascii() and key.isalnum()):
        raise ConfigError(f"start_dictation_shortcut {text!r}: the key must be one letter or digit")
    if not modifiers & (_MODIFIERS["cmd"] | _MODIFIERS["ctrl"] | _MODIFIERS["alt"]):
        raise ConfigError(f"start_dictation_shortcut {text!r}: use at least one of cmd, ctrl or alt")
    return Shortcut(modifiers, key)


class HotkeyBackend(Protocol):
    def keycode_for(self, char: str) -> int | None: ...
    def register(self, keycode: int, modifiers: int, callback: Callable[[], None]) -> None: ...
    def pump(self, seconds: float) -> None: ...


class StartDictationHotkey:
    """A registered shortcut; `run` serves its presses until `stop` is set."""

    def __init__(self, backend: HotkeyBackend) -> None:
        self._backend = backend

    def run(self, stop: threading.Event) -> None:
        # Short slices keep Python's signal handlers responsive.
        while not stop.is_set():
            self._backend.pump(0.25)


def _thread(task: Callable[[], None]) -> None:
    threading.Thread(target=task, name="start-dictation", daemon=True).start()


def register_start_dictation(
    config: Config,
    *,
    backend: HotkeyBackend | None = None,
    send: Callable[[list[str]], int] = notify.main,
    load: Callable[..., Config] = load_config,
    spawn: Callable[[Callable[[], None]], None] = _thread,
) -> StartDictationHotkey | None:
    """Register the configured shortcut for this process. Never raises: a problem is logged."""
    text = config.start_dictation_shortcut.strip()
    if not text:
        return None
    path = config.config_path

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
        shortcut = parse_shortcut(text)
        if backend is None:
            from voice_for_terminal.macos import MacHotkeys

            backend = MacHotkeys()
        keycode = backend.keycode_for(shortcut.key)
        if keycode is None:
            raise OSError(f"no key types {shortcut.key!r} on this keyboard layout")
        backend.register(keycode, shortcut.modifiers, lambda: spawn(press))
    except (ConfigError, OSError) as exc:
        logger.warning(
            "Start-Dictation shortcut %s is not active: %s. Pick another with install.sh or "
            "`start_dictation_shortcut` in %s, then restart the Receiver.",
            text, exc, path,
        )
        return None
    if not config.ntfy_topic_url.strip():
        logger.warning(_NO_TOPIC, text, path)
    logger.info("Start-Dictation shortcut %s is active", text)
    return StartDictationHotkey(backend)


_NO_TOPIC = (
    "Start-Dictation shortcut %s needs `ntfy_topic_url`: set it to your ntfy topic URL in %s "
    "(for example \"https://ntfy.sh/replace-with-unguessable-topic\"); the shortcut does nothing until then."
)


def main(argv: list[str] | None = None) -> int:
    """`python -m voice_for_terminal.hotkey choices`: one `value<TAB>label` line per choice for install.sh."""
    if argv is None:
        argv = sys.argv[1:]
    if argv != ["choices"]:
        print("usage: python -m voice_for_terminal.hotkey choices", file=sys.stderr)
        return 2
    layout = None
    if sys.platform == "darwin":
        try:
            from voice_for_terminal.macos import MacLayout

            layout = MacLayout()
        except OSError:
            pass
    for value, label in SHORTCUT_CHOICES:
        # Offer only shortcuts whose key exists on the active layout.
        if layout is None or layout.keycode_for(parse_shortcut(value).key) is not None:
            print(f"{value}\t{label}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
