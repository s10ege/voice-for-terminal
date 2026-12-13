"""Unit tests for audio byte decoding error handling."""

from __future__ import annotations

import io
import math
import struct
import wave
import pytest

from voicebridge.transcribe import AudioDecodeError, decode_audio_bytes


def _make_wav_bytes(duration_s: float = 0.25, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    n_samples = int(duration_s * sample_rate)
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_samples):
            val = int(16000 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate))
            frames.extend(struct.pack("<h", val))
        wav.writeframes(bytes(frames))
    return buf.getvalue()


def test_decode_audio_bytes_rejects_empty_payload() -> None:
    with pytest.raises(AudioDecodeError, match="Empty audio body"):
        decode_audio_bytes(b"")


def test_decode_audio_bytes_rejects_corrupt_bytes() -> None:
    with pytest.raises(AudioDecodeError, match="Could not decode audio"):
        decode_audio_bytes(b"definitely-not-valid-audio-bytes")


def test_decode_audio_bytes_decodes_valid_audio() -> None:
    audio = decode_audio_bytes(_make_wav_bytes(duration_s=0.25, sample_rate=16000))
    assert audio.ndim == 1
    assert 3500 <= audio.size <= 4500
