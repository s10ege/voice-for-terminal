"""Unit tests for audio byte decoding error handling."""

from __future__ import annotations

import io

import av
import numpy as np
import pytest

from voicebridge.transcribe import AudioDecodeError, decode_audio_bytes


AAC_FRAME_SAMPLES = 1024


def _make_aac_m4a_sine(duration_s: float, sample_rate: int) -> bytes:
    """Encode a continuous 440 Hz mono sine as AAC in an .m4a container, like the iOS recorder."""
    n_samples = int(duration_s * sample_rate)
    t = np.arange(n_samples) / sample_rate
    pcm = (0.5 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
    buf = io.BytesIO()
    with av.open(buf, mode="w", format="mp4") as container:
        stream = container.add_stream("aac", rate=sample_rate, layout="mono")
        for start in range(0, n_samples, AAC_FRAME_SAMPLES):
            chunk = pcm[start : start + AAC_FRAME_SAMPLES].reshape(1, -1)
            frame = av.AudioFrame.from_ndarray(chunk, format="fltp", layout="mono")
            frame.sample_rate = sample_rate
            frame.pts = start
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return buf.getvalue()


def _longest_exact_zero_run(audio: np.ndarray) -> int:
    edges = np.diff(np.concatenate(([0], (audio == 0).astype(np.int8), [0])))
    runs = np.flatnonzero(edges == -1) - np.flatnonzero(edges == 1)
    return int(runs.max()) if runs.size else 0


def test_decode_audio_bytes_rejects_empty_payload() -> None:
    with pytest.raises(AudioDecodeError, match="Empty audio body"):
        decode_audio_bytes(b"")


def test_decode_audio_bytes_rejects_corrupt_bytes() -> None:
    with pytest.raises(AudioDecodeError, match="Could not decode audio"):
        decode_audio_bytes(b"definitely-not-valid-audio-bytes")


@pytest.mark.parametrize("source_rate", [16000, 48000])
def test_decode_aac_keeps_length_and_continuity(source_rate: int) -> None:
    duration_s = 10.0
    audio = decode_audio_bytes(_make_aac_m4a_sine(duration_s, source_rate))

    assert audio.ndim == 1
    assert abs(audio.size - int(duration_s * 16000)) <= AAC_FRAME_SAMPLES
    assert _longest_exact_zero_run(audio) < 16
