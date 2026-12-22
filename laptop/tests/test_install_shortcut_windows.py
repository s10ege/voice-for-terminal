"""Tests for the Start-Dictation shortcut picker in install.ps1, run on its own in Windows PowerShell."""

from __future__ import annotations

from collections.abc import Sequence
import os
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest


INSTALL_SCRIPT = Path(__file__).resolve().parents[2] / "install.ps1"
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="install.ps1 needs Windows PowerShell")


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def pick(
    config: Path,
    *,
    answers: Sequence[str] | None,
    topic: str = "",
    python_exe: str = sys.executable,
) -> str:
    """Run the picker; `answers` supplies replies to Read-Host, None leaves no one to ask."""
    if answers is None:
        read_host = ""
    else:
        items = ", ".join(_ps_quote(item) for item in answers)
        read_host = (
            f"$script:_answers = @({items}); $script:_index = 0; "
            "function Read-Host { "
            "$i = [Math]::Min($script:_index, $script:_answers.Count - 1); "
            "$script:_index++; $script:_answers[$i] }; "
        )
    script = (
        "$ErrorActionPreference = 'Stop'; "
        f"$ast = [Management.Automation.Language.Parser]::ParseFile({_ps_quote(str(INSTALL_SCRIPT))}, [ref]$null, [ref]$null); "
        "$names = 'Write-Info', 'Write-Warn', 'Select-StartDictationShortcut'; "
        "$ast.FindAll({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and "
        "$names -contains $node.Name }, $true) | ForEach-Object { Invoke-Expression $_.Extent.Text }; "
        f"$ConfigFile = {_ps_quote(str(config))}; $VenvPython = {_ps_quote(python_exe)}; {read_host}"
        f"Select-StartDictationShortcut {_ps_quote(topic)}"
    )
    env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout
    return result.stdout


def saved(config: Path) -> str:
    return tomllib.loads(config.read_text(encoding="utf-8"))["start_dictation_shortcut"]


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text('token = "t"\n', encoding="utf-8")
    return path


def test_install_ps1_has_no_paste_shortcut_prompt() -> None:
    text = INSTALL_SCRIPT.read_text(encoding="utf-8")
    assert "Select-StartDictationShortcut" in text
    assert "paste shortcut" not in text.lower()
    assert "paste_shortcut" not in text.lower()


@windows_only
def test_no_one_to_ask_takes_the_default_and_an_upgrade_keeps_it(config: Path) -> None:
    output = pick(config, answers=None)
    assert saved(config) == "ctrl+alt+v"
    assert "Keyboard layout:" in output
    menu = [line for line in output.splitlines() if line.lstrip()[:2] in {f"{n})" for n in range(1, 6)}]
    assert len(menu) == 5
    assert "Ctrl+Alt+V  (default)" in menu[0]
    assert "s) Skip - no shortcut" in output
    assert "no one to ask" in output
    assert "ntfy_topic_url" in output

    before = config.read_bytes()
    rerun = pick(config, answers=("2",))
    assert "keeping the choice saved" in rerun
    assert "Ctrl+Alt+V" not in rerun
    assert config.read_bytes() == before


@windows_only
def test_upgrade_keeps_a_skipped_choice(config: Path) -> None:
    pick(config, answers=("s",), topic="https://ntfy.example/topic")
    assert saved(config) == ""
    before = config.read_bytes()

    rerun = pick(config, answers=("1",), topic="https://ntfy.example/topic")

    assert "keeping the choice saved" in rerun
    assert config.read_bytes() == before


@windows_only
@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        (("",), "ctrl+alt+v"),
        (("2",), "ctrl+alt+b"),
        (("s",), ""),
        (("S",), ""),
        (("9", "x", "5"), "ctrl+alt+m"),
        (("y",), "ctrl+alt+v"),
        (("9",), "ctrl+alt+v"),
    ],
)
def test_the_answer_is_saved(config: Path, answers: tuple[str, ...], expected: str) -> None:
    pick(config, answers=answers, topic="https://ntfy.example/topic")
    assert saved(config) == expected


@windows_only
def test_a_configured_topic_needs_no_note(config: Path) -> None:
    assert "does nothing until" not in pick(config, answers=("",), topic="https://ntfy.example/topic")


@windows_only
def test_failing_choices_command_warns_without_modifying_config(config: Path, tmp_path: Path) -> None:
    before = config.read_bytes()
    failing = tmp_path / "fail.cmd"
    failing.write_text("@echo off\r\nexit /b 1\r\n", encoding="ascii")

    output = pick(config, answers=None, python_exe=str(failing))

    assert "Could not list Start-Dictation shortcuts" in output
    assert config.read_bytes() == before
