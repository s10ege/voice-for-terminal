"""Tests for the speed command that prints the expected seconds per typical Dictation."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

import pytest

from voice_for_terminal import speed


def test_seconds_per_dictation_is_the_median_after_an_untimed_warm_up(monkeypatch: pytest.MonkeyPatch) -> None:
    durations = iter([100.0, 3.0, 1.0, 2.0])
    clock = [0.0]
    calls: list[bytes] = []

    class FakeTranscriber:
        def transcribe(self, audio_bytes: bytes, *, language: str | None = None) -> str:
            calls.append(audio_bytes)
            clock[0] += next(durations)
            return "text"

    monkeypatch.setattr(speed.time, "perf_counter", lambda: clock[0])

    assert speed.seconds_per_dictation(FakeTranscriber(), b"clip") == 2.0
    assert calls == [b"clip"] * 4


def test_speed_command_rejects_an_invalid_engine(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text('engine = "whisper.cpp"\n', encoding="utf-8")

    assert speed.main(["--config", str(config_path)]) == 1
    assert "engine must be one of" in capsys.readouterr().err


def test_speed_command_times_the_sample_clip(tmp_path: Path) -> None:
    """Runs a real (tiny) model, like the end-to-end Receiver check."""
    config_path = tmp_path / "config.toml"
    config_path.write_text('model = "tiny.en"\ndevice = "cpu"\n', encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-m", "voice_for_terminal.speed", "--config", str(config_path)],
        capture_output=True,
        text=True,
        timeout=600,
    )

    assert result.returncode == 0, result.stderr
    assert "Speech engine: engine=faster-whisper model=tiny.en device=cpu compute_type=int8" in result.stdout
    assert re.search(
        r"^Expected speed: about \d+\.\d s per typical Dictation \(timed on the bundled 6-second sample Clip\)\.$",
        result.stdout,
        re.MULTILINE,
    ), result.stdout
