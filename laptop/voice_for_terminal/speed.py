"""Measure how long a typical Dictation takes to become a Transcript on this computer."""

from __future__ import annotations

import argparse
from pathlib import Path
import statistics
import sys
import time
import wave

from voice_for_terminal.config import ConfigError, load_config
from voice_for_terminal.engine import choice_in_use, load_transcriber
from voice_for_terminal.server import Transcriber
from voice_for_terminal.transcribe import AudioDecodeError, TranscriptionError


SAMPLE_CLIP = Path(__file__).resolve().parent / "samples" / "sample_dictation.wav"
TIMED_RUNS = 3


def seconds_per_dictation(transcriber: Transcriber, clip: bytes, runs: int = TIMED_RUNS) -> float:
    """Median seconds to transcribe `clip`, after one untimed warm-up run."""
    transcriber.transcribe(clip)
    timings = []
    for _ in range(runs):
        started = time.perf_counter()
        transcriber.transcribe(clip)
        timings.append(time.perf_counter() - started)
    return statistics.median(timings)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="voice-for-terminal-speed",
        description="Transcribe the bundled sample Clip and print the expected seconds per typical Dictation.",
    )
    parser.add_argument("--config", help="Path to config.toml (default: ~/.config/voice-for-terminal/config.toml)")
    args = parser.parse_args(argv)

    try:
        config = load_config(config_path=args.config)
        config.validate_engine()
        transcriber, choice = load_transcriber(config)
        seconds = seconds_per_dictation(transcriber, SAMPLE_CLIP.read_bytes())
    except (ConfigError, TranscriptionError, AudioDecodeError, OSError) as exc:
        print(f"voice-for-terminal-speed: {exc}", file=sys.stderr)
        return 1

    with wave.open(str(SAMPLE_CLIP), "rb") as wav:
        clip_seconds = wav.getnframes() / wav.getframerate()
    print(f"Speech engine: {choice_in_use(transcriber, choice).describe()}")
    print(
        f"Expected speed: about {seconds:.1f} s per typical Dictation "
        f"(timed on the bundled {clip_seconds:.0f}-second sample Clip)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
