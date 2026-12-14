"""Unit tests for the VoiceBridge laptop dictation client and silence detector."""

from __future__ import annotations

import io
from pathlib import Path
import socket
import subprocess
import wave

import numpy as np
import pytest

from voicebridge.client import (
    AudioCaptureError,
    DictationClientError,
    SAMPLE_RATE,
    SilenceDetector,
    StopReason,
    SubprocessMicSource,
    WavAudioSource,
    build_capture_command,
    check_health,
    dictate_timeout_for_duration,
    encode_pcm16_to_m4a,
    is_receiver_healthy,
    pcm16_power_db,
    post_dictate,
    record_until_silence,
    select_capture_backend,
)
from voicebridge.server import MAX_BODY_BYTES
from voicebridge.transcribe import AudioDecodeError, TranscriptionError, decode_audio_bytes

from test_server import running_server


FIXTURE_WAV = Path(__file__).resolve().parent / "fixtures" / "sample_dictation.wav"


def _sine_pcm16(duration_s: float, *, amplitude: float = 0.5, sample_rate: int = SAMPLE_RATE) -> bytes:
    n_samples = int(round(duration_s * sample_rate))
    t = np.arange(n_samples, dtype=np.float32) / sample_rate
    wave_f32 = amplitude * np.sin(2.0 * np.pi * 440.0 * t)
    return (np.clip(wave_f32, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def _silence_pcm16(duration_s: float, *, sample_rate: int = SAMPLE_RATE) -> bytes:
    n_samples = int(round(duration_s * sample_rate))
    return np.zeros(n_samples, dtype="<i2").tobytes()


def _write_wav(
    path: Path,
    pcm_bytes: bytes,
    *,
    sample_rate: int = SAMPLE_RATE,
    channels: int = 1,
    sampwidth: int = 2,
) -> Path:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return path


def test_silence_detector_continues_during_speech() -> None:
    detector = SilenceDetector(
        silence_threshold_db=-45.0,
        silence_duration=2.0,
        initial_no_speech_timeout=8.0,
        max_duration=120.0,
    )
    for step in range(20):
        assert detector.process_sample(-18.0, step * 0.5) is None
    assert detector.has_detected_speech is True


def test_silence_detector_stops_after_ten_seconds_of_silence_following_speech() -> None:
    detector = SilenceDetector()
    assert detector.silence_duration == 10.0
    assert detector.process_sample(-20.0, 0.0) is None
    assert detector.process_sample(-22.0, 0.5) is None
    # Silence begins at t = 1.0
    assert detector.process_sample(-60.0, 1.0) is None
    assert detector.process_sample(-55.0, 10.9) is None
    assert detector.process_sample(-58.0, 11.0) == StopReason.SILENCE_AFTER_SPEECH


def test_silence_detector_resuming_speech_resets_silence_timer() -> None:
    detector = SilenceDetector()
    assert detector.process_sample(-25.0, 0.0) is None
    assert detector.process_sample(-60.0, 0.5) is None
    assert detector.process_sample(-60.0, 9.5) is None
    # Brief speech resets the trailing silence timer
    assert detector.process_sample(-30.0, 10.0) is None
    assert detector.process_sample(-60.0, 10.5) is None
    assert detector.process_sample(-60.0, 20.4) is None
    assert detector.process_sample(-60.0, 20.5) == StopReason.SILENCE_AFTER_SPEECH


def test_silence_detector_default_no_speech_timeout_is_eight_seconds() -> None:
    detector = SilenceDetector()
    assert detector.process_sample(-60.0, 0.0) is None
    assert detector.process_sample(-50.0, 7.9) is None
    assert detector.has_detected_speech is False
    assert detector.process_sample(-50.0, 8.0) == StopReason.NO_SPEECH_TIMEOUT


def test_silence_detector_default_max_duration_is_300_seconds() -> None:
    detector = SilenceDetector()
    assert detector.max_duration == 300.0
    assert detector.process_sample(-15.0, 0.0) is None
    assert detector.process_sample(-15.0, 299.9) is None
    assert detector.process_sample(-15.0, 300.0) == StopReason.MAX_DURATION_REACHED


def test_silence_detector_exact_threshold_counts_as_silence() -> None:
    detector = SilenceDetector(silence_threshold_db=-45.0)
    assert detector.process_sample(-45.0, 0.0) is None
    assert detector.has_detected_speech is False
    assert detector.process_sample(-44.9, 0.5) is None
    assert detector.has_detected_speech is True


def test_silence_detector_reset_clears_state() -> None:
    detector = SilenceDetector(silence_duration=2.0, initial_no_speech_timeout=5.0)
    assert detector.process_sample(-20.0, 0.0) is None
    assert detector.process_sample(-60.0, 1.0) is None
    assert detector.process_sample(-60.0, 3.0) == StopReason.SILENCE_AFTER_SPEECH

    detector.reset()
    assert detector.has_detected_speech is False
    assert detector.process_sample(-60.0, 10.0) is None
    assert detector.process_sample(-60.0, 14.9) is None
    assert detector.process_sample(-60.0, 15.0) == StopReason.NO_SPEECH_TIMEOUT


def test_pcm16_power_db_for_silence_and_sine() -> None:
    assert pcm16_power_db(b"") == -160.0
    assert pcm16_power_db(_silence_pcm16(0.1)) == -160.0
    # 0.5-amplitude sine has RMS = 0.5 / sqrt(2) -> ~ -9.03 dBFS
    db = pcm16_power_db(_sine_pcm16(0.1, amplitude=0.5))
    assert -9.5 < db < -8.5


def test_record_until_silence_stops_after_trailing_silence_from_wav(tmp_path: Path) -> None:
    wav_path = _write_wav(
        tmp_path / "speech_then_silence.wav",
        _sine_pcm16(1.0) + _silence_pcm16(12.0),
    )
    result = record_until_silence(WavAudioSource(wav_path))

    assert result.stop_reason == StopReason.SILENCE_AFTER_SPEECH
    assert result.has_speech is True
    assert result.pcm_bytes
    # 1.0s speech + ~10.0s trailing silence (stops well before the 13.0s EOF)
    assert 10.9 <= result.duration_seconds <= 11.3


def test_record_until_silence_cancels_on_no_speech_timeout_from_wav(tmp_path: Path) -> None:
    wav_path = _write_wav(tmp_path / "only_silence.wav", _silence_pcm16(10.0))
    result = record_until_silence(WavAudioSource(wav_path))

    assert result.stop_reason == StopReason.NO_SPEECH_TIMEOUT
    assert result.has_speech is False
    assert result.pcm_bytes == b""
    assert 7.9 <= result.duration_seconds <= 8.2


def test_record_until_silence_enforces_max_duration_cap(tmp_path: Path) -> None:
    wav_path = _write_wav(tmp_path / "long_speech.wav", _sine_pcm16(5.0))
    detector = SilenceDetector(max_duration=1.5)
    result = record_until_silence(WavAudioSource(wav_path), detector=detector)

    assert result.stop_reason == StopReason.MAX_DURATION_REACHED
    assert result.has_speech is True
    assert 1.4 <= result.duration_seconds <= 1.6


def test_record_until_silence_with_bundled_sample_and_aac_roundtrip() -> None:
    result = record_until_silence(
        WavAudioSource(FIXTURE_WAV),
        detector=SilenceDetector(silence_duration=2.0),
    )
    assert result.stop_reason == StopReason.SILENCE_AFTER_SPEECH
    assert result.has_speech is True
    assert result.duration_seconds < 5.6

    m4a = encode_pcm16_to_m4a(result.pcm_bytes, sample_rate=result.sample_rate)
    assert len(m4a) > 1000
    decoded = decode_audio_bytes(m4a)
    assert decoded.ndim == 1
    assert decoded.size > SAMPLE_RATE * 2


def test_dictate_timeout_scales_with_audio_duration() -> None:
    assert dictate_timeout_for_duration(None) == 30.0
    assert dictate_timeout_for_duration(0.0) == 30.0
    assert dictate_timeout_for_duration(5.0) == 40.0
    assert dictate_timeout_for_duration(60.0) == 150.0
    assert dictate_timeout_for_duration(300.0) == 600.0
    assert dictate_timeout_for_duration(900.0) == 600.0


def test_record_until_silence_stops_early_on_user_request_and_keeps_audio(tmp_path: Path) -> None:
    speech_wav = _write_wav(tmp_path / "long_speech.wav", _sine_pcm16(5.0))
    calls = {"n": 0}

    def stop_after_one_second() -> bool:
        calls["n"] += 1
        return calls["n"] >= 10

    result = record_until_silence(WavAudioSource(speech_wav), stop_requested=stop_after_one_second)

    assert result.stop_reason == StopReason.USER_STOPPED
    assert result.has_speech is True
    assert result.duration_seconds == pytest.approx(1.0)
    assert len(result.pcm_bytes) == SAMPLE_RATE * 2

    silent_wav = _write_wav(tmp_path / "silence.wav", _silence_pcm16(5.0))
    result = record_until_silence(WavAudioSource(silent_wav), stop_requested=lambda: True)

    assert result.stop_reason == StopReason.USER_STOPPED
    assert result.has_speech is False
    assert len(result.pcm_bytes) == int(SAMPLE_RATE * 0.1) * 2


def test_wav_audio_source_rejects_non_16khz_mono_s16(tmp_path: Path) -> None:
    mono_48k = _sine_pcm16(0.5, sample_rate=48_000)
    samples = np.frombuffer(mono_48k, dtype="<i2")
    stereo_48k = np.column_stack((samples, samples)).reshape(-1).tobytes()
    wav_path = _write_wav(
        tmp_path / "stereo_48k.wav",
        stereo_48k,
        sample_rate=48_000,
        channels=2,
    )

    with pytest.raises(AudioCaptureError, match="16 kHz mono 16-bit"):
        with WavAudioSource(wav_path):
            pass


def test_select_capture_backend_and_commands() -> None:
    all_bins = {
        "parec": "/usr/bin/parec",
        "pw-record": "/usr/bin/pw-record",
        "arecord": "/usr/bin/arecord",
    }
    assert select_capture_backend(all_bins.get) == "parec"
    assert select_capture_backend({"pw-record": "/usr/bin/pw-record"}.get) == "pw-record"
    assert select_capture_backend({"arecord": "/usr/bin/arecord"}.get) == "arecord"
    assert select_capture_backend({}.get) == "none"

    assert build_capture_command("parec", "/usr/bin/parec") == [
        "/usr/bin/parec",
        "--raw",
        "--format=s16le",
        "--rate=16000",
        "--channels=1",
        "--latency-msec=100",
    ]
    assert build_capture_command("pw-record", "/usr/bin/pw-record") == [
        "/usr/bin/pw-record",
        "--raw",
        "--format=s16",
        "--rate=16000",
        "--channels=1",
        "-",
    ]
    assert build_capture_command("arecord", "/usr/bin/arecord") == [
        "/usr/bin/arecord",
        "-q",
        "-t",
        "raw",
        "-f",
        "S16_LE",
        "-r",
        "16000",
        "-c",
        "1",
        "-",
    ]


def test_subprocess_mic_source_reassembles_partial_reads_and_terminates() -> None:
    class PartialReader:
        def __init__(self, payloads: list[bytes]) -> None:
            self._payloads = iter(payloads)
            self.closed = False

        def read(self, _n: int) -> bytes:
            return next(self._payloads, b"")

        def close(self) -> None:
            self.closed = True

    class FakeProc:
        def __init__(self) -> None:
            self.stdout = PartialReader([b"ab", b"cd", b""])
            self.stderr = io.BytesIO(b"")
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
    with SubprocessMicSource(["parec"], popen=lambda *_a, **_kw: proc) as mic:
        assert mic.read_chunk(2) == b"abcd"
    assert proc.terminated is True
    assert proc.stdout.closed is True


def test_subprocess_mic_source_raises_on_nonzero_exit() -> None:
    class FailingProc:
        def __init__(self) -> None:
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"Connection failure: Connection refused\n")

        def poll(self) -> int:
            return 1

        def terminate(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            return 1

    with SubprocessMicSource(["parec"], popen=lambda *_a, **_kw: FailingProc()) as mic:
        with pytest.raises(AudioCaptureError, match="Connection refused"):
            mic.read_chunk(1600)


def test_client_health_and_dictate_match_server_contract() -> None:
    with running_server(token="my-secret-token", paste_enabled=False) as (addr, stub, _pasted):
        base_url = f"http://{addr[0]}:{addr[1]}"
        check_health(base_url)
        assert is_receiver_healthy(base_url) is True

        transcript = post_dictate(base_url, "my-secret-token", b"fake-m4a-bytes")
        assert transcript == "merhaba Claude Code"
        assert stub.received == [b"fake-m4a-bytes"]


def test_client_maps_http_error_statuses_like_ios() -> None:
    with running_server(token="right-token", paste_enabled=False) as (addr, _stub, _pasted):
        base_url = f"http://{addr[0]}:{addr[1]}"
        with pytest.raises(DictationClientError, match="Unauthorized") as exc_info:
            post_dictate(base_url, "wrong-token", b"audio")
        assert exc_info.value.status_code == 401

    def bad_audio(_data: bytes) -> str:
        raise AudioDecodeError("corrupt")

    with running_server(transcribe_fn=bad_audio, paste_enabled=False) as (addr, _stub, _pasted):
        base_url = f"http://{addr[0]}:{addr[1]}"
        with pytest.raises(DictationClientError, match="400") as exc_info:
            post_dictate(base_url, "test-secret", b"bad")
        assert exc_info.value.status_code == 400

    def failing(_data: bytes) -> str:
        raise TranscriptionError("oom")

    with running_server(transcribe_fn=failing, paste_enabled=False) as (addr, _stub, _pasted):
        base_url = f"http://{addr[0]}:{addr[1]}"
        with pytest.raises(DictationClientError, match="503") as exc_info:
            post_dictate(base_url, "test-secret", b"audio")
        assert exc_info.value.status_code == 503


def test_client_validates_token_and_payload_before_sending() -> None:
    with pytest.raises(DictationClientError, match="Missing bearer token"):
        post_dictate("http://127.0.0.1:1", "   ", b"abc")

    with pytest.raises(DictationClientError, match="Recording is empty"):
        post_dictate("http://127.0.0.1:1", "tok", b"")

    with pytest.raises(DictationClientError, match="Recording too large"):
        post_dictate("http://127.0.0.1:1", "tok", b"x" * (MAX_BODY_BYTES + 1))


def test_is_receiver_healthy_returns_false_on_closed_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert is_receiver_healthy(f"http://127.0.0.1:{port}", timeout=0.5) is False
