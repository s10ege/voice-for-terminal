"""Unit tests for audio byte decoding error handling."""

from __future__ import annotations

import io
import logging
from types import SimpleNamespace

import av
import faster_whisper
from faster_whisper import tokenizer as faster_whisper_tokenizer
import numpy as np
import pytest

from voicebridge.transcribe import (
    WHISPER_LANGUAGES,
    AudioDecodeError,
    UnsupportedLanguageError,
    WhisperTranscriber,
    decode_audio_bytes,
    normalize_language_code,
)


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


def test_whisper_languages_matches_faster_whisper() -> None:
    assert WHISPER_LANGUAGES == frozenset(faster_whisper_tokenizer._LANGUAGE_CODES)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("tr", "tr"),
        ("en", "en"),
        ("TR", "tr"),
        (" en ", "en"),
        ("de", "de"),
        ("yue", "yue"),
    ],
)
def test_normalize_language_code_accepts_supported_codes(raw: str, expected: str) -> None:
    assert normalize_language_code(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "auto",
        "xx",
        "turkish",
        "tr-TR",
        "en_US",
        "tr, en",
        "tr\n",
        "İ",
        "türkçe",
    ],
)
def test_normalize_language_code_rejects_invalid_values(raw: str) -> None:
    with pytest.raises(UnsupportedLanguageError):
        normalize_language_code(raw)


def test_whisper_transcriber_language_override_preserves_config_and_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen_languages: list[str | None] = []

    class FakeWhisperModel:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def transcribe(self, audio: object, **kwargs: object):
            lang = kwargs.get("language")
            seen_languages.append(lang if isinstance(lang, str) or lang is None else str(lang))
            reported = lang if lang is not None else "tr"
            prob = 1.0 if lang is not None else 0.94
            info = SimpleNamespace(duration=0.5, language=reported, language_probability=prob)
            return iter([SimpleNamespace(text="merhaba")]), info

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisperModel)
    audio = _make_aac_m4a_sine(0.5, 16000)

    caplog.set_level(logging.INFO, logger="voicebridge.transcribe")

    configured = WhisperTranscriber("large-v3-turbo", device="cpu", language="tr")
    assert configured.transcribe(audio) == "merhaba"
    assert configured.transcribe(audio, language="en") == "merhaba"
    assert configured.transcribe(audio) == "merhaba"
    assert seen_languages == ["tr", "en", "tr"]
    assert "detected_lang=en prob=1.00" in caplog.text
    assert "detected_lang=tr prob=1.00" in caplog.text

    auto_transcriber = WhisperTranscriber("large-v3-turbo", device="cpu", language="")
    assert auto_transcriber.transcribe(audio) == "merhaba"
    assert auto_transcriber.transcribe(audio, language="tr") == "merhaba"
    assert seen_languages == ["tr", "en", "tr", None, "tr"]

    with pytest.raises(UnsupportedLanguageError):
        auto_transcriber.transcribe(audio, language="xx")
    assert len(seen_languages) == 5
