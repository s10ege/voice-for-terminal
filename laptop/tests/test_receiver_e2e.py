"""End-to-end Receiver check: a real server process transcribes the bundled sample Clip.

Downloads MLX turbo on supported Macs and a tiny CPU model elsewhere.
Pasting is switched off, so no desktop session is required.
"""

from __future__ import annotations

from collections.abc import Iterator
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import time
import wave

import jiwer
import pytest

from voice_for_terminal.client import (
    SAMPLE_RATE,
    encode_pcm16_to_m4a,
    is_receiver_healthy,
    post_dictate,
)
from voice_for_terminal.speed import SAMPLE_CLIP


FIXTURE_WAV = SAMPLE_CLIP
EXPECTED_TRANSCRIPT = "testing local dictation one two three"
MAX_WORD_ERROR_RATE = 0.25
EXPECT_MLX = (
    sys.platform == "darwin"
    and platform.machine() == "arm64"
    and int(platform.mac_ver()[0].split(".")[0]) >= 14
)
STARTUP_TIMEOUT_SECONDS = 600.0
TOKEN = "e2e-test-token"

_DIGIT_WORDS = {"1": "one", "2": "two", "3": "three"}


def _normalize(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return " ".join(_DIGIT_WORDS.get(word, word) for word in words)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _read_log(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


@pytest.fixture
def receiver_url(tmp_path: Path) -> Iterator[str]:
    port = _free_port()
    config_path = tmp_path / "config.toml"
    overrides = [] if EXPECT_MLX else ['model = "tiny.en"', 'device = "cpu"']
    config_path.write_text(
        "\n".join(
            [
                f'token = "{TOKEN}"',
                'host = "127.0.0.1"',
                f"port = {port}",
                *overrides,
                "paste_enabled = false",
                "",
            ]
        ),
        encoding="utf-8",
    )
    log_path = tmp_path / "receiver.log"
    url = f"http://127.0.0.1:{port}"

    with log_path.open("wb") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "voice_for_terminal.server", "--config", str(config_path), "--no-paste"],
            stdout=log,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        try:
            deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
            while not is_receiver_healthy(url):
                if proc.poll() is not None:
                    pytest.fail(f"Receiver exited with code {proc.returncode} before it was healthy:\n{_read_log(log_path)}")
                if time.monotonic() > deadline:
                    pytest.fail(f"Receiver not healthy after {STARTUP_TIMEOUT_SECONDS:.0f}s:\n{_read_log(log_path)}")
                time.sleep(0.5)
            if EXPECT_MLX:
                log_text = _read_log(log_path)
                assert "Speech engine: engine=mlx model=mlx-community/whisper-large-v3-turbo " in log_text, log_text
            yield url
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)


def test_sample_clip_is_transcribed_with_pasting_off(receiver_url: str) -> None:
    with wave.open(str(FIXTURE_WAV), "rb") as wav:
        assert wav.getframerate() == SAMPLE_RATE
        pcm = wav.readframes(wav.getnframes())
    clip = encode_pcm16_to_m4a(pcm)

    transcript = post_dictate(receiver_url, TOKEN, clip)

    assert jiwer.wer(EXPECTED_TRANSCRIPT, _normalize(transcript)) <= MAX_WORD_ERROR_RATE, transcript
