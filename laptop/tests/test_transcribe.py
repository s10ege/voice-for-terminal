"""Unit tests for audio byte decoding error handling."""

from __future__ import annotations

import io
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import av
import faster_whisper
import numpy as np
import pytest

from voice_for_terminal import transcribe
from voice_for_terminal.transcribe import AudioDecodeError, WhisperTranscriber, decode_audio_bytes


AAC_FRAME_SAMPLES = 1024


def _make_aac_m4a_sine(duration_s: float, sample_rate: int) -> bytes:
    """Encode a continuous 440 Hz mono sine as AAC in an .m4a container, like the iOS recorder."""
    t = np.arange(int(duration_s * sample_rate)) / sample_rate
    return _make_aac_m4a((0.5 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32), sample_rate)


def _make_aac_m4a(pcm: np.ndarray, sample_rate: int) -> bytes:
    """Encode mono float32 samples as AAC in an .m4a container."""
    buf = io.BytesIO()
    with av.open(buf, mode="w", format="mp4") as container:
        stream = container.add_stream("aac", rate=sample_rate, layout="mono")
        for start in range(0, pcm.size, AAC_FRAME_SAMPLES):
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


def _encode_silence(container_format: str, codec: str, seconds: float, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with av.open(buf, mode="w", format=container_format) as container:
        stream = container.add_stream(codec, rate=sample_rate, layout="mono")
        frame_samples = stream.codec_context.frame_size or 4096
        sample_format = stream.codec_context.format.name
        for start in range(0, int(seconds * sample_rate), frame_samples):
            frame = av.AudioFrame(format=sample_format, layout="mono", samples=frame_samples)
            for plane in frame.planes:
                plane.update(bytes(plane.buffer_size))
            frame.sample_rate, frame.pts = sample_rate, start
            container.mux(stream.encode(frame))
        container.mux(stream.encode(None))
    return buf.getvalue()


# The app, the demo and the iOS Shortcut send .m4a. The speed check reads .wav, the accuracy benchmark .wav and .mp3.
@pytest.mark.parametrize("container_format,codec", [("mp4", "aac"), ("ipod", "aac"), ("mp4", "alac"),
                                                    ("wav", "pcm_s16le"), ("mp3", "libmp3lame")])
def test_documented_audio_formats_are_read(container_format: str, codec: str) -> None:
    assert abs(decode_audio_bytes(_encode_silence(container_format, codec, 1)).size - 16000) < 5000


@pytest.mark.parametrize("container_format,codec", [("flac", "flac"), ("ogg", "libopus"), ("matroska", "aac"),
                                                    ("adts", "aac"), ("aiff", "pcm_s16be")])
def test_other_audio_formats_are_refused(container_format: str, codec: str) -> None:
    clip = _encode_silence(container_format, codec, 1, sample_rate=48000)
    with pytest.raises(AudioDecodeError, match="Could not decode audio"):
        decode_audio_bytes(clip)


def test_the_clip_length_limit_is_thirty_minutes_and_a_little_slack() -> None:
    assert 30 * 60 < transcribe.MAX_CLIP_SECONDS <= 31 * 60


def test_a_clip_as_long_as_the_app_records_is_decoded_whole() -> None:
    clip = _encode_silence("mp4", "aac", 301)
    assert abs(decode_audio_bytes(clip).size / 16000 - 301) < 0.5


@pytest.mark.parametrize("sample_rate", [16000, 8, 1])
def test_decoding_stops_at_the_clip_length_limit(sample_rate: int, monkeypatch: pytest.MonkeyPatch) -> None:
    decoded_seconds = 0.0

    class CountingResampler:
        def __init__(self, **kwargs: object) -> None:
            self._real = real_resampler(**kwargs)

        def resample(self, frame: av.AudioFrame | None) -> list[av.AudioFrame]:
            nonlocal decoded_seconds
            if frame is not None:
                decoded_seconds += frame.samples / frame.sample_rate
            return self._real.resample(frame)

    real_resampler = av.AudioResampler
    monkeypatch.setattr(av, "AudioResampler", CountingResampler)
    monkeypatch.setattr(transcribe, "MAX_CLIP_SECONDS", 10.0)
    clip = _encode_silence("wav", "pcm_s16le", 40, sample_rate=sample_rate)
    with pytest.raises(AudioDecodeError, match="longer than 30 minutes"):
        decode_audio_bytes(clip)
    assert decoded_seconds <= 10


@pytest.mark.parametrize("source_rate", [16000, 48000])
def test_decode_aac_keeps_length_and_continuity(source_rate: int) -> None:
    duration_s = 10.0
    audio = decode_audio_bytes(_make_aac_m4a_sine(duration_s, source_rate))

    assert audio.ndim == 1
    assert abs(audio.size - int(duration_s * 16000)) <= AAC_FRAME_SAMPLES
    assert _longest_exact_zero_run(audio) < 16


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

    caplog.set_level(logging.INFO, logger="voice_for_terminal.transcribe")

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


def test_windows_nvidia_dll_folders_go_on_the_process_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The layout of the pinned nvidia-cublas-cu12 and nvidia-cudnn-cu12 Windows wheels."""
    cublas, cudnn = tmp_path / "nvidia" / "cublas" / "bin", tmp_path / "nvidia" / "cudnn" / "bin"
    for folder, names in ((cublas, ("cublas64_12.dll", "cublasLt64_12.dll")), (cudnn, ("cudnn64_9.dll",))):
        folder.mkdir(parents=True)
        for name in names:
            (folder / name).touch()
    loaded: list[str] = []
    monkeypatch.setattr(transcribe.ctypes, "CDLL", loaded.append)
    monkeypatch.setenv("PATH", "original")

    transcribe._add_nvidia_dll_folders([str(tmp_path / "no-packages"), str(tmp_path)])

    assert os.environ["PATH"].split(os.pathsep) == [str(cublas), str(cudnn), "original"]
    # Loaded by full path, so a CUDA_PATH install with the same file name cannot win.
    assert loaded == [str(cublas / "cublasLt64_12.dll"), str(cublas / "cublas64_12.dll")]


def test_windows_nvidia_dll_folders_leave_a_cpu_only_install_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", "original")

    transcribe._add_nvidia_dll_folders([str(tmp_path)])

    assert os.environ["PATH"] == "original"
