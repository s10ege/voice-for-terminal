"""Tests for paste backend selection and newline sanitization."""

from __future__ import annotations

import errno
import subprocess
import threading
import time
import traceback
from typing import Callable
from unittest.mock import Mock

import pytest

from voice_for_terminal.paste import (
    OMARCHY_PASTE_CMD,
    PasteError,
    paste_text,
    sanitize_for_paste,
    select_paste_backend,
)
from voice_for_terminal.win32 import Foreground, Win32Error


def test_sanitize_removes_newlines_and_preserves_turkish_utf8() -> None:
    raw = "  Merhaba dünya,\nClaude Code'da branch'i rebase et!\r\nŞimdi çalıştır.  \n"
    cleaned = sanitize_for_paste(raw)
    assert "\n" not in cleaned
    assert "\r" not in cleaned
    assert cleaned == "Merhaba dünya, Claude Code'da branch'i rebase et! Şimdi çalıştır."


CONTROL_CHARACTERS = [chr(code) for code in (*range(0x20), *range(0x7F, 0xA0), 0x2028, 0x2029)]


@pytest.mark.parametrize("platform,tools", [
    ("linux", {OMARCHY_PASTE_CMD: "/fake/omarchy"}), ("linux", {"wl-copy": "/fake/wl-copy", "wtype": "/fake/wtype"}),
    ("darwin", {}), ("win32", {}),
], ids=["omarchy", "wayland", "macos", "windows"])
def test_pasted_text_holds_printable_characters_on_every_backend(platform: str, tools: dict[str, str]) -> None:
    pasted: list[str] = []

    def fake_run(cmd: list[str], **kwargs: object) -> None:
        if "input" in kwargs:
            pasted.append(kwargs["input"].decode("utf-8"))  # type: ignore[union-attr]
        elif "--universal" in cmd:
            pasted.append(cmd[-1])

    desktop = Mock()
    desktop.set_clipboard_text.side_effect = pasted.append
    desktop.foreground.return_value = Foreground("terminal.exe")
    text = "".join(f"a{character}b" for character in CONTROL_CHARACTERS)

    paste_text(text, which=tools.get, run=fake_run, sleep=lambda _: None, platform=platform,
               desktop=desktop, keyboard=Mock())

    assert set(pasted) == {"a b" * len(CONTROL_CHARACTERS)}


@pytest.mark.parametrize("text", [
    "Şimdi çalıştır: ığüşöç İ", "naïve café e\u0301", "日本語 한국어 العربية עברית हिन्दी", "👩\u200d💻 👍🏽 ❤\ufe0f 🇹🇷",
    "می\u200cخواهم", "a\u00a0b\u202fc", "\u200fשלום\u200e", "~/code $(x) `y` | \\ \"z\"",
])
def test_sanitize_keeps_ordinary_text_as_it_is(text: str) -> None:
    assert sanitize_for_paste(text) == text


def test_select_paste_backend_prefers_omarchy() -> None:
    bins = {
        OMARCHY_PASTE_CMD: "/usr/bin/omarchy-clipboard-paste-text",
        "wl-copy": "/usr/bin/wl-copy",
        "wtype": "/usr/bin/wtype",
    }
    assert select_paste_backend(bins.get) == "omarchy"


def test_select_paste_backend_falls_back_to_wayland() -> None:
    bins = {
        "wl-copy": "/usr/bin/wl-copy",
        "wtype": "/usr/bin/wtype",
    }
    assert select_paste_backend(bins.get) == "wayland"


def test_select_paste_backend_returns_none_when_incomplete() -> None:
    assert select_paste_backend({"wl-copy": "/usr/bin/wl-copy"}.get) == "none"
    assert select_paste_backend({"wtype": "/usr/bin/wtype"}.get) == "none"
    assert select_paste_backend({}.get) == "none"


def test_paste_uses_omarchy_universal_without_enter() -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> None:
        calls.append((cmd, kwargs))

    bins = {OMARCHY_PASTE_CMD: "/usr/bin/omarchy-clipboard-paste-text"}
    backend = paste_text("Merhaba\nworld\n", which=bins.get, run=fake_run, sleep=lambda _: None, platform="linux")

    assert backend == "omarchy"
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd == ["/usr/bin/omarchy-clipboard-paste-text", "--universal", "Merhaba world"]
    assert kwargs["check"] is True
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL


def test_paste_falls_back_to_wl_copy_both_selections_and_wtype_shift_insert() -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []
    sleeps: list[float] = []

    def fake_run(cmd: list[str], **kwargs: object) -> None:
        calls.append((cmd, kwargs))

    bins = {"wl-copy": "/usr/bin/wl-copy", "wtype": "/usr/bin/wtype"}
    backend = paste_text(
        "Türkçe + English test\n",
        which=bins.get,
        run=fake_run,
        sleep=sleeps.append,
        platform="linux",
    )

    assert backend == "wayland"
    assert len(calls) == 3
    # Without a type, wl-copy offers a text such as "Pipe to grep" as a mail, which no terminal pastes.
    assert calls[0][0] == ["/usr/bin/wl-copy", "--type", "text/plain"]
    assert calls[1][0] == ["/usr/bin/wl-copy", "--primary", "--type", "text/plain"]
    for _cmd, kwargs in calls[:2]:
        assert kwargs["input"] == "Türkçe + English test".encode("utf-8")
        assert kwargs["stdout"] is subprocess.DEVNULL
        assert kwargs["stderr"] is subprocess.DEVNULL
    assert sleeps == [0.15, 0.15]
    assert calls[2][0] == ["/usr/bin/wtype", "-M", "shift", "-k", "Insert", "-m", "shift"]


def test_paste_noop_on_whitespace_only() -> None:
    called = False

    def fake_run(*_args: object, **_kwargs: object) -> None:
        nonlocal called
        called = True

    assert paste_text("   \n\r\t ", which={}.get, run=fake_run, platform="linux") == "noop"
    assert not called


def test_without_wtype_the_text_is_copied_and_the_paste_still_counts_as_failed() -> None:
    calls: list[tuple[list[str], object]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> None:
        calls.append((cmd, kwargs.get("input")))

    with pytest.raises(PasteError, match="wtype is missing. The Transcript is on the clipboard"):
        paste_text(TRANSCRIPT, which={"wl-copy": "/usr/bin/wl-copy"}.get, run=fake_run, sleep=lambda _: None,
                   platform="linux")

    copied = TRANSCRIPT.encode("utf-8")
    text = ["--type", "text/plain"]
    assert calls == [(["/usr/bin/wl-copy", *text], copied), (["/usr/bin/wl-copy", "--primary", *text], copied)]


@pytest.mark.parametrize(("offered", "is_pasted"), [
    ('wl_registry@2.global(44, "zwp_primary_selection_device_manager_v1", 1)', True),
    ('wl_registry@2.global(25, "zwlr_data_control_manager_v1", 2)\n'
     "zwlr_data_control_device_v1@5.primary_selection(zwlr_data_control_offer_v1@4278190081)", False),
    ("Failed to connect to a Wayland server", True),
])
def test_without_a_primary_selection_the_text_is_copied_and_no_key_is_pressed(offered: str, is_pasted: bool) -> None:
    calls: list[str] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> Mock:
        calls.append(cmd[0])
        return Mock(stderr=offered.encode())

    def paste() -> str:
        return paste_text(TRANSCRIPT, which=lambda name: None if name == OMARCHY_PASTE_CMD else name, run=fake_run,
                          sleep=lambda _: None, platform="linux")

    if is_pasted:
        assert paste() == "wayland"
    else:
        with pytest.raises(PasteError, match="primary selection is off.*The Transcript is on the clipboard"):
            paste()
    assert calls == ["wl-copy", "wl-copy", "wl-paste", *(["wtype"] if is_pasted else [])]


def test_paste_raises_when_no_backend() -> None:
    with pytest.raises(PasteError, match="No supported paste tool"):
        paste_text("hello", which={}.get, platform="linux")


def test_paste_wraps_subprocess_failure() -> None:
    def failing_run(cmd: list[str], **_kwargs: object) -> None:
        raise subprocess.CalledProcessError(1, cmd)

    bins = {OMARCHY_PASTE_CMD: "/usr/bin/omarchy-clipboard-paste-text"}
    with pytest.raises(PasteError, match="omarchy universal paste failed"):
        paste_text("hello", which=bins.get, run=failing_run, platform="linux")


TRANSCRIPT = "gizli dünya passphrase"


def _assert_hides_the_transcript(error: PasteError) -> None:
    # The printed traceback includes the chained errors, as logger.exception would log them.
    printed = str(error) + "".join(traceback.format_exception(error))
    for word in TRANSCRIPT.split():
        assert word not in printed


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (lambda cmd: subprocess.CalledProcessError(3, cmd, output=TRANSCRIPT, stderr=TRANSCRIPT), "exit code 3"),
        (lambda cmd: subprocess.TimeoutExpired(cmd, 5.0), "no answer within 5 seconds"),
        (lambda cmd: FileNotFoundError(errno.ENOENT, "No such file or directory", cmd[0]), "No such file or directory"),
    ],
    ids=["failed", "timed-out", "missing"],
)
@pytest.mark.parametrize(
    ("platform", "tool"),
    [("linux", OMARCHY_PASTE_CMD), ("linux", "wl-copy"), ("linux", "wtype"), ("darwin", "pbcopy")],
)
def test_failed_paste_command_names_tool_and_reason_but_not_the_transcript(
    platform: str, tool: str, failure: Callable[[list[str]], Exception], reason: str
) -> None:
    def failing_run(cmd: list[str], **_kwargs: object) -> None:
        if cmd[0].endswith(f"/{tool}"):
            # Every tool fails as if it got the Transcript as an argument, so none can start leaking it.
            raise failure(cmd if TRANSCRIPT in cmd else [*cmd, TRANSCRIPT])

    with pytest.raises(PasteError) as error:
        paste_text(
            TRANSCRIPT,
            which=lambda name: None if name == OMARCHY_PASTE_CMD and name != tool else f"/fake/{name}",
            run=failing_run,
            sleep=lambda _: None,
            platform=platform,
            keyboard=Mock(),
        )

    assert f"{tool}: {reason}" in str(error.value)
    _assert_hides_the_transcript(error.value)


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (Win32Error("opening the clipboard failed (Windows error 5)"), "opening the clipboard failed (Windows error 5)"),
        (PermissionError(errno.EACCES, "Access is denied"), "Access is denied"),
    ],
)
@pytest.mark.parametrize("step", ["set_clipboard_text", "send_chord"])
def test_failed_windows_paste_names_the_reason_but_not_the_transcript(step: str, failure: OSError, reason: str) -> None:
    desktop = Mock()
    desktop.foreground.return_value = Foreground("")
    # A chained error that holds the Transcript must not be printed either.
    failure.__cause__ = ValueError(TRANSCRIPT)
    getattr(desktop, step).side_effect = failure

    with pytest.raises(PasteError) as error:
        paste_text(TRANSCRIPT, sleep=lambda _: None, platform="win32", desktop=desktop)

    assert str(error.value) == f"Windows paste failed: {reason}"
    _assert_hides_the_transcript(error.value)


class FakeWaylandRunner:
    """Fake wl-copy, wtype and omarchy tools sharing one clipboard, slow enough to expose overlap."""

    def __init__(self) -> None:
        self.clipboard: str | None = None
        self.pasted: list[str] = []
        self.in_flight = 0
        self.max_in_flight = 0
        self._guard = threading.Lock()

    def which(self, name: str) -> str | None:
        return f"/fake/{name}"

    def sleep(self, _seconds: float) -> None:
        time.sleep(0.05)

    def run(self, cmd: list[str], **kwargs: object) -> None:
        tool = cmd[0].rsplit("/", 1)[-1]
        if tool == "wl-copy":
            if "--primary" not in cmd:
                self.clipboard = kwargs["input"].decode("utf-8")  # type: ignore[union-attr]
        elif tool == "wtype":
            self.pasted.append(self.clipboard or "")
        elif tool == OMARCHY_PASTE_CMD:
            with self._guard:
                self.in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.in_flight)
            time.sleep(0.05)
            self.pasted.append(cmd[-1])
            with self._guard:
                self.in_flight -= 1


@pytest.mark.parametrize("omarchy", [False, True])
def test_concurrent_wayland_pastes_are_serialized(omarchy: bool) -> None:
    fake = FakeWaylandRunner()
    which = fake.which if omarchy else lambda name: None if name == OMARCHY_PASTE_CMD else fake.which(name)

    threads = [
        threading.Thread(
            target=paste_text, args=(text,), kwargs={"which": which, "run": fake.run, "sleep": fake.sleep, "platform": "linux"}
        )
        for text in ("alpha", "bravo")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert sorted(fake.pasted) == ["alpha", "bravo"]
    assert fake.max_in_flight <= 1


@pytest.mark.parametrize("backend", ["wayland", "omarchy", "windows"])
def test_next_paste_waits_until_the_previous_keystroke_has_settled(backend: str) -> None:
    clipboard: list[str] = []
    keystrokes: list[str] = []

    class FakeDesktop:
        def set_clipboard_text(self, text: str) -> None:
            clipboard.append(text)

        def foreground(self) -> Foreground:
            return Foreground("")

        def send_chord(self, _keys: object) -> None:
            keystrokes.append(clipboard[-1])

    def fake_run(cmd: list[str], **kwargs: object) -> None:
        if cmd[0] == "/fake/wl-copy" and "--primary" not in cmd:
            clipboard.append(kwargs["input"].decode("utf-8"))  # type: ignore[union-attr]
        elif cmd[0] == "/fake/wtype":
            keystrokes.append(clipboard[-1])
        elif cmd[0] == f"/fake/{OMARCHY_PASTE_CMD}":
            clipboard.append(cmd[-1])
            keystrokes.append(cmd[-1])

    def paste(text: str, sleep: Callable[[float], None]) -> str:
        return paste_text(
            text,
            which=lambda name: None if name == OMARCHY_PASTE_CMD and backend != "omarchy" else f"/fake/{name}",
            run=fake_run,
            sleep=sleep,
            platform="win32" if backend == "windows" else "linux",
            desktop=FakeDesktop(),
        )

    second = threading.Thread(target=paste, args=("bravo", lambda _: None), daemon=True)
    clipboard_after_settle: list[str] = []

    def first_sleep(_seconds: float) -> None:
        if keystrokes:
            second.start()
            second.join(timeout=0.1)
            clipboard_after_settle.extend(clipboard)

    assert paste("alpha", first_sleep) == backend
    assert clipboard_after_settle == ["alpha"]

    second.join(timeout=5)
    assert keystrokes == ["alpha", "bravo"]
