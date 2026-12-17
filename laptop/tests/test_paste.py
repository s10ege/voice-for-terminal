"""Tests for paste backend selection and newline sanitization."""

from __future__ import annotations

import subprocess
import pytest

from voice_for_terminal.paste import (
    OMARCHY_PASTE_CMD,
    PasteError,
    paste_text,
    sanitize_for_paste,
    select_paste_backend,
)


def test_sanitize_removes_newlines_and_preserves_turkish_utf8() -> None:
    raw = "  Merhaba dünya,\nClaude Code'da branch'i rebase et!\r\nŞimdi çalıştır.  \n"
    cleaned = sanitize_for_paste(raw)
    assert "\n" not in cleaned
    assert "\r" not in cleaned
    assert cleaned == "Merhaba dünya, Claude Code'da branch'i rebase et! Şimdi çalıştır."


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
    assert calls[0][0] == ["/usr/bin/wl-copy"]
    assert calls[1][0] == ["/usr/bin/wl-copy", "--primary"]
    for _cmd, kwargs in calls[:2]:
        assert kwargs["input"] == "Türkçe + English test".encode("utf-8")
        assert kwargs["stdout"] is subprocess.DEVNULL
        assert kwargs["stderr"] is subprocess.DEVNULL
    assert sleeps == [0.15]
    assert calls[2][0] == ["/usr/bin/wtype", "-M", "shift", "-k", "Insert", "-m", "shift"]


def test_paste_noop_on_whitespace_only() -> None:
    called = False

    def fake_run(*_args: object, **_kwargs: object) -> None:
        nonlocal called
        called = True

    assert paste_text("   \n\r\t ", which={}.get, run=fake_run, platform="linux") == "noop"
    assert not called


def test_paste_raises_when_no_backend() -> None:
    with pytest.raises(PasteError, match="No supported paste tool"):
        paste_text("hello", which={}.get, platform="linux")


def test_paste_wraps_subprocess_failure() -> None:
    def failing_run(cmd: list[str], **_kwargs: object) -> None:
        raise subprocess.CalledProcessError(1, cmd)

    bins = {OMARCHY_PASTE_CMD: "/usr/bin/omarchy-clipboard-paste-text"}
    with pytest.raises(PasteError, match="omarchy universal paste failed"):
        paste_text("hello", which=bins.get, run=failing_run, platform="linux")
