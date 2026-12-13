"""One-command laptop demo: starts local receiver if needed and dictates from the microphone."""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import subprocess
import sys
import time
from typing import Callable, TextIO

from voicebridge.client import (
    AudioCaptureError,
    AudioSource,
    DEFAULT_MAX_DURATION,
    DEFAULT_NO_SPEECH_TIMEOUT,
    DEFAULT_SILENCE_DURATION,
    DEFAULT_SILENCE_THRESHOLD_DB,
    DictationClientError,
    SilenceDetector,
    StopReason,
    WavAudioSource,
    encode_pcm16_to_m4a,
    format_base_url,
    is_receiver_healthy,
    open_default_microphone,
    post_dictate,
    record_until_silence,
)
from voicebridge.config import Config, ConfigError, load_config


DEFAULT_STARTUP_TIMEOUT = 300.0
DEFAULT_POLL_INTERVAL = 0.25


class DemoError(RuntimeError):
    """Raised when the demo launcher cannot start or reach the local receiver."""


@dataclass(slots=True)
class DemoTurnResult:
    """Outcome of one dictation turn."""

    transcript: str | None
    stop_reason: StopReason
    audio_duration_seconds: float
    elapsed_seconds: float


def build_server_command(
    config_path: str | Path | None = None,
    *,
    no_paste: bool = False,
    python_executable: str = sys.executable,
) -> list[str]:
    """Build the command line to launch `voicebridge.server` in the same Python environment."""
    cmd = [python_executable, "-m", "voicebridge.server"]
    if config_path is not None:
        cmd.extend(["--config", str(config_path)])
    if no_paste:
        cmd.append("--no-paste")
    return cmd


def wait_for_receiver(
    base_url: str,
    proc: subprocess.Popen[object] | None = None,
    *,
    timeout: float = DEFAULT_STARTUP_TIMEOUT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    health_check: Callable[[str], bool] = is_receiver_healthy,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Poll `GET /health` until the receiver is ready, exits early, or times out."""
    deadline = monotonic() + timeout
    while True:
        if health_check(base_url):
            return
        if proc is not None:
            rc = proc.poll()
            if rc is not None:
                raise DemoError(f"Local receiver exited before becoming healthy (exit code {rc}).")
        if monotonic() >= deadline:
            raise DemoError(
                f"Timed out waiting for local receiver at {base_url} after {timeout:.0f}s."
            )
        remaining = deadline - monotonic()
        sleep(min(poll_interval, max(0.0, remaining)))


def stop_receiver(proc: subprocess.Popen[object] | None, *, timeout: float = 5.0) -> None:
    """Gracefully terminate a receiver subprocess started by the demo launcher."""
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2.0)


@contextmanager
def managed_receiver(
    config: Config,
    *,
    config_path: str | Path | None = None,
    no_paste: bool = False,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    health_check: Callable[[str], bool] = is_receiver_healthy,
    popen: Callable[..., subprocess.Popen[object]] = subprocess.Popen,
    out: TextIO | None = None,
) -> Iterator[tuple[str, bool]]:
    """Ensure the local receiver is healthy, starting and cleaning up a child process if needed.

    Yields `(base_url, started_here)`.
    """
    out_stream = out if out is not None else sys.stdout
    base_url = format_base_url(config.host, config.port)
    if health_check(base_url):
        print(f"Receiver already running at {base_url}.", file=out_stream, flush=True)
        if no_paste:
            print(
                "Note: --no-paste only applies when voicebridge-demo starts the receiver; "
                "the running receiver keeps its current paste setting.",
                file=out_stream,
                flush=True,
            )
        yield base_url, False
        return

    cmd = build_server_command(config_path, no_paste=no_paste)
    paste_label = "off" if (no_paste or not config.paste_enabled) else "on"
    print(
        f"Starting local receiver at {base_url} "
        f"(model={config.model_path}, device={config.device}, paste={paste_label})...",
        file=out_stream,
        flush=True,
    )
    print(
        "Waiting for Whisper model to load (first run downloads model weights)...",
        file=out_stream,
        flush=True,
    )
    try:
        proc = popen(cmd)
    except OSError as exc:
        raise DemoError(f"Failed to start local receiver: {exc}") from exc

    try:
        wait_for_receiver(
            base_url,
            proc,
            timeout=startup_timeout,
            poll_interval=poll_interval,
            health_check=health_check,
        )
        print(f"Receiver ready at {base_url}.", file=out_stream, flush=True)
        yield base_url, True
    finally:
        if proc.poll() is None:
            print("Stopping local receiver...", file=out_stream, flush=True)
        stop_receiver(proc)


def dictate_once(
    base_url: str,
    token: str,
    source_factory: Callable[[], AudioSource],
    *,
    detector: SilenceDetector | None = None,
    encode_fn: Callable[..., bytes] = encode_pcm16_to_m4a,
    post_fn: Callable[..., str] = post_dictate,
    out: TextIO | None = None,
) -> DemoTurnResult:
    """Capture one utterance until silence and POST it to `/dictate`."""
    out_stream = out if out is not None else sys.stdout
    active_detector = detector if detector is not None else SilenceDetector()
    print(
        f"Listening... speak now (auto-stops after {active_detector.silence_duration:.1f}s "
        f"silence, {active_detector.initial_no_speech_timeout:.1f}s no-speech cancel).",
        file=out_stream,
        flush=True,
    )
    recording = record_until_silence(source_factory(), detector=active_detector)

    if not recording.has_speech or recording.stop_reason == StopReason.NO_SPEECH_TIMEOUT:
        return DemoTurnResult(
            transcript=None,
            stop_reason=recording.stop_reason,
            audio_duration_seconds=recording.duration_seconds,
            elapsed_seconds=0.0,
        )

    print("Transcribing...", file=out_stream, flush=True)
    m4a_bytes = encode_fn(recording.pcm_bytes, sample_rate=recording.sample_rate)
    started = time.perf_counter()
    transcript = post_fn(base_url, token, m4a_bytes)
    elapsed = time.perf_counter() - started

    return DemoTurnResult(
        transcript=transcript,
        stop_reason=recording.stop_reason,
        audio_duration_seconds=recording.duration_seconds,
        elapsed_seconds=elapsed,
    )


def _print_turn_result(turn: DemoTurnResult, *, out: TextIO | None = None) -> None:
    out_stream = out if out is not None else sys.stdout
    if turn.transcript is None:
        print("No speech detected (cancelled).", file=out_stream, flush=True)
        return
    if turn.transcript:
        print(
            f"Transcript ({turn.elapsed_seconds:.2f}s): {turn.transcript}",
            file=out_stream,
            flush=True,
        )
    else:
        print(f"Transcript ({turn.elapsed_seconds:.2f}s): (empty)", file=out_stream, flush=True)


def run_demo_loop(
    base_url: str,
    token: str,
    source_factory: Callable[[], AudioSource],
    *,
    detector: SilenceDetector | None = None,
    input_fn: Callable[[str], str] = input,
    post_fn: Callable[..., str] = post_dictate,
    encode_fn: Callable[..., bytes] = encode_pcm16_to_m4a,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Run an interactive loop so the user can dictate multiple times."""
    out_stream = out if out is not None else sys.stdout
    err_stream = err if err is not None else sys.stderr
    active_detector = detector if detector is not None else SilenceDetector()
    first = True
    while True:
        prompt = (
            "Press Enter to start speaking (or 'q' + Enter / Ctrl+C to quit): "
            if first
            else "Press Enter to speak again (or 'q' + Enter / Ctrl+C to quit): "
        )
        first = False
        try:
            reply = input_fn(prompt)
        except (EOFError, KeyboardInterrupt):
            print("", file=out_stream, flush=True)
            return 0

        if reply.strip().lower() in {"q", "quit", "exit"}:
            return 0

        try:
            turn = dictate_once(
                base_url,
                token,
                source_factory,
                detector=active_detector,
                encode_fn=encode_fn,
                post_fn=post_fn,
                out=out_stream,
            )
        except KeyboardInterrupt:
            print("\nStopped.", file=out_stream, flush=True)
            return 0
        except (AudioCaptureError, DictationClientError) as exc:
            print(f"voicebridge-demo: {exc}", file=err_stream, flush=True)
            continue

        _print_turn_result(turn, out=out_stream)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voicebridge-demo",
        description=(
            "One-command VoiceBridge laptop demo: starts the local receiver if needed, "
            "records from the microphone until silence, and POSTs to /dictate."
        ),
    )
    parser.add_argument(
        "--config",
        help="Path to config.toml (default: ~/.config/voicebridge/config.toml)",
    )
    parser.add_argument(
        "--no-paste",
        action="store_true",
        help="Pass --no-paste to the receiver when starting it (print transcript without pasting)",
    )
    parser.add_argument(
        "--wav",
        help="Feed a WAV file instead of the default microphone (runs once and exits)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Record a single utterance immediately and exit",
    )
    parser.add_argument(
        "--silence-threshold-db",
        type=float,
        default=DEFAULT_SILENCE_THRESHOLD_DB,
        help=f"RMS silence threshold in dBFS (default: {DEFAULT_SILENCE_THRESHOLD_DB})",
    )
    parser.add_argument(
        "--silence-duration",
        type=float,
        default=DEFAULT_SILENCE_DURATION,
        help=f"Trailing silence seconds before auto-stop (default: {DEFAULT_SILENCE_DURATION})",
    )
    parser.add_argument(
        "--no-speech-timeout",
        type=float,
        default=DEFAULT_NO_SPEECH_TIMEOUT,
        help=f"Seconds without speech before cancelling (default: {DEFAULT_NO_SPEECH_TIMEOUT})",
    )
    parser.add_argument(
        "--max-duration",
        type=float,
        default=DEFAULT_MAX_DURATION,
        help=f"Hard maximum recording duration in seconds (default: {DEFAULT_MAX_DURATION})",
    )
    parser.add_argument(
        "--startup-timeout",
        type=float,
        default=DEFAULT_STARTUP_TIMEOUT,
        help=f"Max seconds to wait for receiver startup/model load (default: {DEFAULT_STARTUP_TIMEOUT:.0f})",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    try:
        config = load_config(config_path=args.config)
        config.validate_for_server()
        detector = SilenceDetector(
            silence_threshold_db=args.silence_threshold_db,
            silence_duration=args.silence_duration,
            initial_no_speech_timeout=args.no_speech_timeout,
            max_duration=args.max_duration,
        )
        if args.startup_timeout <= 0:
            raise ValueError(f"startup_timeout must be > 0, got {args.startup_timeout}")
    except (ConfigError, ValueError) as exc:
        print(f"voicebridge-demo: {exc}", file=sys.stderr)
        return 1

    if args.wav:
        wav_path = Path(args.wav).expanduser()
        if not wav_path.is_file():
            print(f"voicebridge-demo: WAV file not found: {wav_path}", file=sys.stderr)
            return 1
        source_factory: Callable[[], AudioSource] = lambda: WavAudioSource(wav_path)
    else:
        source_factory = open_default_microphone

    try:
        with managed_receiver(
            config,
            config_path=args.config,
            no_paste=args.no_paste,
            startup_timeout=args.startup_timeout,
        ) as (base_url, _started_here):
            if args.wav or args.once:
                turn = dictate_once(
                    base_url,
                    config.token,
                    source_factory,
                    detector=detector,
                )
                _print_turn_result(turn)
                return 0
            return run_demo_loop(
                base_url,
                config.token,
                source_factory,
                detector=detector,
            )
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
        return 0
    except (DemoError, AudioCaptureError, DictationClientError) as exc:
        print(f"voicebridge-demo: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
