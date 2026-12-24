"""Unit and end-to-end tests for the one-command /voice for terminal laptop demo."""

from __future__ import annotations

import io
import os
from pathlib import Path
import select
import socket
import urllib.request
import wave

import numpy as np
import pytest

from voice_for_terminal.client import (
    DictationClientError,
    SAMPLE_RATE,
    SilenceDetector,
    WavAudioSource,
    is_receiver_healthy,
    post_dictate,
)
from voice_for_terminal.config import Config
from voice_for_terminal.demo import (
    DemoError,
    build_server_command,
    discard_pending_input,
    enter_pressed,
    main,
    managed_receiver,
    run_demo_loop,
    wait_for_receiver,
)
from voice_for_terminal.speed import SAMPLE_CLIP

from test_server import running_server


FIXTURE_WAV = SAMPLE_CLIP


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_silence_wav(path: Path, duration_s: float) -> Path:
    n_samples = int(round(duration_s * SAMPLE_RATE))
    pcm = np.zeros(n_samples, dtype="<i2").tobytes()
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm)
    return path


def test_build_server_command_passes_config_and_no_paste() -> None:
    assert build_server_command(python_executable="/venv/bin/python") == [
        "/venv/bin/python",
        "-m",
        "voice_for_terminal.server",
    ]
    assert build_server_command(
        "/tmp/custom.toml",
        no_paste=True,
        python_executable="/venv/bin/python",
    ) == [
        "/venv/bin/python",
        "-m",
        "voice_for_terminal.server",
        "--config",
        "/tmp/custom.toml",
        "--no-paste",
    ]


def test_wait_for_receiver_detects_early_process_exit() -> None:
    class ExitedProc:
        def poll(self) -> int:
            return 2

    with pytest.raises(DemoError, match="exit code 2"):
        wait_for_receiver(
            "http://127.0.0.1:9999",
            ExitedProc(),  # type: ignore[arg-type]
            timeout=5.0,
            health_check=lambda _url: False,
            sleep=lambda _s: None,
        )


def test_wait_for_receiver_times_out() -> None:
    now = [0.0]

    def fake_monotonic() -> float:
        return now[0]

    def fake_sleep(seconds: float) -> None:
        now[0] += max(seconds, 0.25)

    with pytest.raises(DemoError, match="Timed out"):
        wait_for_receiver(
            "http://127.0.0.1:9999",
            timeout=1.0,
            poll_interval=0.25,
            health_check=lambda _url: False,
            monotonic=fake_monotonic,
            sleep=fake_sleep,
        )


def test_managed_receiver_reuses_already_healthy_server() -> None:
    spawned: list[list[str]] = []
    out = io.StringIO()

    with running_server(token="secret", paste_enabled=False) as (addr, _stub, _pasted):
        cfg = Config(token="secret", host=addr[0], port=addr[1])
        with managed_receiver(
            cfg,
            no_paste=True,
            popen=lambda cmd: spawned.append(cmd),  # type: ignore[arg-type,return-value]
            out=out,
        ) as (base_url, started_here):
            assert base_url == f"http://{addr[0]}:{addr[1]}"
            assert started_here is False
            assert spawned == []

        # Existing receiver must still be healthy after managed_receiver exits.
        assert is_receiver_healthy(f"http://{addr[0]}:{addr[1]}") is True

    output = out.getvalue()
    assert "already running" in output
    assert "--no-paste" in output


def test_requests_to_the_receiver_connect_directly_when_a_proxy_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    # Nothing listens on port 9, so a request that goes to the proxy fails.
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setattr(urllib.request, "_opener", None)  # urlopen reads the variables once.

    with running_server(token="secret", paste_enabled=False) as (addr, _stub, _pasted):
        base_url = f"http://{addr[0]}:{addr[1]}"
        assert is_receiver_healthy(base_url) is True
        assert post_dictate(base_url, "secret", b"audio")


def test_managed_receiver_starts_and_stops_child_process() -> None:
    spawned_cmds: list[list[str]] = []
    checks = iter([False, False, True])

    class FakeProc:
        def __init__(self) -> None:
            self._rc: int | None = None
            self.terminated = False

        def poll(self) -> int | None:
            return self._rc

        def terminate(self) -> None:
            self.terminated = True
            self._rc = 0

        def wait(self, timeout: float | None = None) -> int:
            return 0

    proc = FakeProc()

    def fake_popen(cmd: list[str]) -> FakeProc:
        spawned_cmds.append(cmd)
        return proc

    out = io.StringIO()
    cfg = Config(token="secret", host="127.0.0.1", port=8765, model="tiny.en")
    with managed_receiver(
        cfg,
        config_path="/tmp/demo.toml",
        no_paste=True,
        poll_interval=0.0,
        health_check=lambda _url: next(checks),
        popen=fake_popen,  # type: ignore[arg-type]
        out=out,
    ) as (base_url, started_here):
        assert base_url == "http://127.0.0.1:8765"
        assert started_here is True
        assert spawned_cmds[0][-3:] == ["--config", "/tmp/demo.toml", "--no-paste"]
        assert proc.terminated is False

    assert proc.terminated is True


def test_run_demo_loop_repeats_handles_no_speech_and_exits_on_quit(tmp_path: Path) -> None:
    silent_wav = _write_silence_wav(tmp_path / "silence.wav", 8.5)
    wavs = iter([FIXTURE_WAV, silent_wav, FIXTURE_WAV])
    replies = iter(["", "", "", "q"])
    uploads: list[bytes] = []

    def fake_post(_url: str, _token: str, data: bytes) -> str:
        uploads.append(data)
        if len(uploads) == 2:
            raise DictationClientError("Transcription failed on receiver (503).", status_code=503)
        return "Testing local dictation, 1-2-3."

    out = io.StringIO()
    err = io.StringIO()
    rc = run_demo_loop(
        "http://127.0.0.1:8765",
        "secret",
        lambda: WavAudioSource(next(wavs)),
        detector=SilenceDetector(),
        input_fn=lambda _prompt: next(replies),
        stop_fn=lambda: False,
        post_fn=fake_post,
        out=out,
        err=err,
    )

    assert rc == 0
    # Turn 1 uploaded, turn 2 cancelled on 8s no-speech (not uploaded), turn 3 uploaded and failed gracefully.
    assert len(uploads) == 2
    assert "Testing local dictation, 1-2-3." in out.getvalue()
    assert "No speech detected (cancelled)." in out.getvalue()
    assert "503" in err.getvalue()


def test_enter_pressed_consumes_one_waiting_line() -> None:
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "r") as reader, os.fdopen(write_fd, "w") as writer:
        assert enter_pressed(reader) is False
        writer.write("\n")
        writer.flush()
        assert enter_pressed(reader) is True
        assert enter_pressed(reader) is False


def test_discard_pending_input_drops_enter_typed_before_prompt() -> None:
    master_fd, slave_fd = os.openpty()
    with os.fdopen(slave_fd, "r") as terminal:

        def wait_readable(timeout: float) -> bool:
            ready, _, _ = select.select([terminal], [], [], timeout)
            return bool(ready)

        try:
            os.write(master_fd, b"\n")
            assert wait_readable(1.0)
            assert enter_pressed(terminal) is True
            os.write(master_fd, b"\n")
            assert wait_readable(1.0)
            discard_pending_input(terminal)
            assert not wait_readable(0.2)
            assert enter_pressed(terminal) is False
        finally:
            os.close(master_fd)


def test_run_demo_loop_enter_stops_turn_early_and_sends_recording(tmp_path: Path) -> None:
    n_samples = 10 * SAMPLE_RATE
    t = np.arange(n_samples, dtype=np.float32) / SAMPLE_RATE
    tone = (0.5 * np.sin(2.0 * np.pi * 440.0 * t) * 32767.0).astype("<i2").tobytes()
    long_wav = tmp_path / "ten_seconds_of_speech.wav"
    with wave.open(str(long_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(tone)

    replies = iter(["", "q"])
    polls = {"n": 0}
    sent_pcm: list[bytes] = []

    def enter_after_one_second() -> bool:
        polls["n"] += 1
        return polls["n"] >= 10

    def capture_encode(pcm: bytes, *, sample_rate: int) -> bytes:
        sent_pcm.append(pcm)
        return b"m4a"

    out = io.StringIO()
    rc = run_demo_loop(
        "http://127.0.0.1:8765",
        "secret",
        lambda: WavAudioSource(long_wav),
        input_fn=lambda _prompt: next(replies),
        stop_fn=enter_after_one_second,
        encode_fn=capture_encode,
        post_fn=lambda _url, _token, _data: "stopped early",
        out=out,
        err=io.StringIO(),
    )

    assert rc == 0
    assert "press Enter to stop now" in out.getvalue()
    assert "stopped early" in out.getvalue()
    assert len(sent_pcm) == 1
    assert len(sent_pcm[0]) == SAMPLE_RATE * 2


def test_demo_e2e_starts_real_receiver_with_tiny_cpu_model_and_no_paste(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """End-to-end test: voice-for-terminal-demo spawns real voice_for_terminal.server with tiny.en on CPU + --no-paste."""
    port = _free_port()
    config_file = tmp_path / "demo.toml"
    config_file.write_text(
        "\n".join(
            [
                'token = "e2e-demo-token"',
                'host = "127.0.0.1"',
                f"port = {port}",
                'model = "tiny.en"',
                'device = "cpu"',
                'compute_type = "int8"',
                'language = "en"',
                "paste_enabled = true",
            ]
        ),
        encoding="utf-8",
    )

    rc = main(
        [
            "--config",
            str(config_file),
            "--no-paste",
            "--wav",
            str(FIXTURE_WAV),
        ]
    )
    captured = capsys.readouterr()

    assert rc == 0, f"stderr={captured.err!r} stdout={captured.out!r}"
    assert "Starting local receiver" in captured.out
    assert "paste=off" in captured.out
    assert "Receiver ready" in captured.out

    transcript_lines = [
        line for line in captured.out.splitlines() if line.startswith("Transcript (")
    ]
    assert len(transcript_lines) == 1, f"stdout={captured.out!r}"
    transcript_lower = transcript_lines[0].lower()
    assert "testing" in transcript_lower
    assert "dictation" in transcript_lower

    # Receiver started by voice-for-terminal-demo must be stopped cleanly on exit.
    assert is_receiver_healthy(f"http://127.0.0.1:{port}", timeout=0.5) is False
