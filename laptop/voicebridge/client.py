"""Laptop-side dictation client: silence detection, audio capture, AAC encoding, and HTTP upload.

Mirrors the iPhone app's thresholds and HTTP contract (`ios/VoiceBridge/Core/SilenceDetector.swift`
and `ios/VoiceBridge/Core/DictationClient.swift`).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import io
import json
import math
from pathlib import Path
import shutil
import subprocess
from typing import Callable, Protocol
from urllib import error as urllib_error
from urllib import request as urllib_request
import wave

import numpy as np

from voicebridge.server import MAX_BODY_BYTES


SAMPLE_RATE = 16_000
CHANNELS = 1
SAMPLE_WIDTH_BYTES = 2
AAC_FRAME_SAMPLES = 1024
AAC_BIT_RATE = 32_000

DEFAULT_SILENCE_THRESHOLD_DB = -45.0
DEFAULT_SILENCE_DURATION = 10.0
DEFAULT_NO_SPEECH_TIMEOUT = 8.0
DEFAULT_MAX_DURATION = 300.0
DEFAULT_DICTATE_TIMEOUT = 30.0
MAX_DICTATE_TIMEOUT = 600.0
DICTATE_TIMEOUT_PER_AUDIO_SECOND = 2.0
DEFAULT_CHUNK_DURATION = 0.1
_FLOOR_DB = -160.0
_TIME_EPSILON = 1e-9


class AudioCaptureError(RuntimeError):
    """Raised when microphone or WAV capture fails."""


class DictationClientError(RuntimeError):
    """Raised when talking to the VoiceBridge HTTP receiver fails."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class StopReason(Enum):
    """Reason why an utterance recording stopped."""

    SILENCE_AFTER_SPEECH = "silence_after_speech"
    NO_SPEECH_TIMEOUT = "no_speech_timeout"
    MAX_DURATION_REACHED = "max_duration_reached"
    END_OF_STREAM = "end_of_stream"
    USER_STOPPED = "user_stopped"


class SilenceDetector:
    """Energy-based silence detector matching the iOS app's stop rules.

    Defaults match `SilenceDetector.swift`:
    - `silence_threshold_db = -45.0` dBFS
    - `silence_duration = 10.0` s trailing silence after speech
    - `initial_no_speech_timeout = 8.0` s cancel if no speech is detected
    - `max_duration = 300.0` s hard recording cap (5 minutes)
    """

    def __init__(
        self,
        *,
        silence_threshold_db: float = DEFAULT_SILENCE_THRESHOLD_DB,
        silence_duration: float = DEFAULT_SILENCE_DURATION,
        initial_no_speech_timeout: float = DEFAULT_NO_SPEECH_TIMEOUT,
        max_duration: float = DEFAULT_MAX_DURATION,
    ) -> None:
        if silence_duration <= 0:
            raise ValueError(f"silence_duration must be > 0, got {silence_duration}")
        if initial_no_speech_timeout <= 0:
            raise ValueError(
                f"initial_no_speech_timeout must be > 0, got {initial_no_speech_timeout}"
            )
        if max_duration <= 0:
            raise ValueError(f"max_duration must be > 0, got {max_duration}")

        self.silence_threshold_db = silence_threshold_db
        self.silence_duration = silence_duration
        self.initial_no_speech_timeout = initial_no_speech_timeout
        self.max_duration = max_duration
        self.has_detected_speech = False
        self._start_time: float | None = None
        self._silence_start_time: float | None = None

    def reset(self) -> None:
        self.has_detected_speech = False
        self._start_time = None
        self._silence_start_time = None

    def start(self, timestamp: float = 0.0) -> None:
        """Explicitly anchor the recording start timestamp."""
        self._start_time = timestamp

    def process_sample(self, power_db: float, timestamp: float) -> StopReason | None:
        """Process one power reading (dBFS) at `timestamp` seconds.

        Returns a `StopReason` when recording should stop, or `None` to continue.
        """
        if self._start_time is None:
            self._start_time = timestamp
        origin = self._start_time

        elapsed = max(0.0, timestamp - origin)
        if elapsed + _TIME_EPSILON >= self.max_duration:
            return StopReason.MAX_DURATION_REACHED

        if power_db > self.silence_threshold_db:
            self.has_detected_speech = True
            self._silence_start_time = None
            return None

        if self.has_detected_speech:
            if self._silence_start_time is None:
                self._silence_start_time = timestamp
            if (timestamp - self._silence_start_time) + _TIME_EPSILON >= self.silence_duration:
                return StopReason.SILENCE_AFTER_SPEECH
            return None

        if elapsed + _TIME_EPSILON >= self.initial_no_speech_timeout:
            return StopReason.NO_SPEECH_TIMEOUT
        return None


def pcm16_power_db(pcm_bytes: bytes) -> float:
    """Compute RMS power in dBFS for signed 16-bit little-endian PCM bytes."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % SAMPLE_WIDTH_BYTES)
    if usable <= 0:
        return _FLOOR_DB

    samples = np.frombuffer(pcm_bytes[:usable], dtype="<i2").astype(np.float32) / 32768.0
    rms = float(np.sqrt(np.mean(samples * samples)))
    if rms <= 0.0:
        return _FLOOR_DB
    return max(_FLOOR_DB, 20.0 * math.log10(rms))


class AudioSource(Protocol):
    """Swappable PCM audio source producing 16-bit little-endian mono frames."""

    sample_rate: int

    def __enter__(self) -> AudioSource: ...
    def __exit__(self, exc_type: object, exc: object, tb: object) -> None: ...
    def read_chunk(self, num_frames: int) -> bytes: ...


class WavAudioSource:
    """AudioSource backed by a WAV file (for tests and microphone-free runs)."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self.sample_rate = SAMPLE_RATE
        self._wave_file: wave.Wave_read | None = None

    def __enter__(self) -> WavAudioSource:
        if not self._path.is_file():
            raise AudioCaptureError(f"WAV file not found: {self._path}")
        try:
            wf = wave.open(str(self._path), "rb")
        except (OSError, wave.Error) as exc:
            raise AudioCaptureError(f"Failed to open WAV file {self._path}: {exc}") from exc

        if (
            wf.getnchannels() != CHANNELS
            or wf.getsampwidth() != SAMPLE_WIDTH_BYTES
            or wf.getframerate() != self.sample_rate
        ):
            wf.close()
            raise AudioCaptureError(f"WAV file {self._path} must be 16 kHz mono 16-bit PCM")
        self._wave_file = wf
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        if self._wave_file is not None:
            self._wave_file.close()
            self._wave_file = None

    def read_chunk(self, num_frames: int) -> bytes:
        if self._wave_file is None:
            raise AudioCaptureError("WavAudioSource must be opened with a context manager")
        return self._wave_file.readframes(num_frames)


def select_capture_backend(which: Callable[[str], str | None] = shutil.which) -> str:
    """Choose the best available Linux CLI microphone capture backend on PATH."""
    for name in ("parec", "pw-record", "arecord"):
        if which(name):
            return name
    return "none"


def build_capture_command(
    backend: str,
    binary: str,
    *,
    sample_rate: int = SAMPLE_RATE,
) -> list[str]:
    """Build the subprocess command to stream 16-bit mono little-endian PCM to stdout."""
    if backend == "parec":
        return [
            binary,
            "--raw",
            "--format=s16le",
            f"--rate={sample_rate}",
            "--channels=1",
            "--latency-msec=100",
        ]
    if backend == "pw-record":
        return [
            binary,
            "--raw",
            "--format=s16",
            f"--rate={sample_rate}",
            "--channels=1",
            "-",
        ]
    if backend == "arecord":
        return [
            binary,
            "-q",
            "-t",
            "raw",
            "-f",
            "S16_LE",
            "-r",
            str(sample_rate),
            "-c",
            "1",
            "-",
        ]
    raise AudioCaptureError(f"Unsupported capture backend: {backend!r}")


class SubprocessMicSource:
    """Default microphone capture using standard Linux audio utilities (`parec`/`pw-record`/`arecord`)."""

    def __init__(
        self,
        cmd: list[str],
        *,
        sample_rate: int = SAMPLE_RATE,
        popen: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
    ) -> None:
        self._cmd = cmd
        self.sample_rate = sample_rate
        self._popen = popen
        self._proc: subprocess.Popen[bytes] | None = None

    def __enter__(self) -> SubprocessMicSource:
        try:
            self._proc = self._popen(
                self._cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise AudioCaptureError(f"Failed to start microphone capture ({self._cmd[0]}): {exc}") from exc
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()

    def read_chunk(self, num_frames: int) -> bytes:
        proc = self._proc
        if proc is None or proc.stdout is None:
            raise AudioCaptureError("SubprocessMicSource must be opened with a context manager")

        target_bytes = num_frames * SAMPLE_WIDTH_BYTES
        chunks: list[bytes] = []
        remaining = target_bytes
        while remaining > 0:
            data = proc.stdout.read(remaining)
            if not data:
                break
            chunks.append(data)
            remaining -= len(data)

        result = b"".join(chunks)
        if not result:
            rc = proc.poll()
            if rc is not None and rc != 0:
                stderr_text = ""
                if proc.stderr is not None:
                    stderr_text = proc.stderr.read().decode("utf-8", errors="replace").strip()
                detail = f": {stderr_text}" if stderr_text else ""
                raise AudioCaptureError(
                    f"Microphone capture ({self._cmd[0]}) exited with code {rc}{detail}"
                )
        return result


def open_default_microphone(
    *,
    sample_rate: int = SAMPLE_RATE,
    which: Callable[[str], str | None] = shutil.which,
) -> AudioSource:
    """Create an AudioSource for the default system microphone."""
    backend = select_capture_backend(which)
    if backend != "none":
        binary = which(backend)
        assert binary is not None
        cmd = build_capture_command(backend, binary, sample_rate=sample_rate)
        return SubprocessMicSource(cmd, sample_rate=sample_rate)

    raise AudioCaptureError(
        "No microphone capture backend found on PATH "
        "(expected parec, pw-record, or arecord - e.g. install pipewire-pulse or alsa-utils)."
    )


@dataclass(slots=True)
class RecordingResult:
    """Captured PCM audio and the stop reason reported by `SilenceDetector`."""

    pcm_bytes: bytes
    sample_rate: int
    duration_seconds: float
    stop_reason: StopReason
    has_speech: bool


def record_until_silence(
    source: AudioSource,
    *,
    detector: SilenceDetector | None = None,
    chunk_duration: float = DEFAULT_CHUNK_DURATION,
    stop_requested: Callable[[], bool] | None = None,
) -> RecordingResult:
    """Record mono s16le PCM from `source` until silence stop, timeout, cap, user stop, or EOF.

    A user stop (`stop_requested()` returning True) keeps the audio even without detected speech,
    like the iPhone app's second press.
    """
    if chunk_duration <= 0:
        raise ValueError(f"chunk_duration must be > 0, got {chunk_duration}")

    active_detector = detector if detector is not None else SilenceDetector()
    active_detector.reset()
    active_detector.start(0.0)

    chunk_frames = max(1, int(round(source.sample_rate * chunk_duration)))
    chunks: list[bytes] = []
    total_frames = 0
    stop_reason: StopReason | None = None

    with source:
        while True:
            raw = source.read_chunk(chunk_frames)
            if not raw:
                break

            usable = len(raw) - (len(raw) % SAMPLE_WIDTH_BYTES)
            if usable <= 0:
                continue
            chunk = raw[:usable]
            chunks.append(chunk)
            total_frames += usable // SAMPLE_WIDTH_BYTES

            timestamp = total_frames / source.sample_rate
            power_db = pcm16_power_db(chunk)
            decision = active_detector.process_sample(power_db, timestamp)
            if decision is None and stop_requested is not None and stop_requested():
                decision = StopReason.USER_STOPPED
            if decision is not None:
                stop_reason = decision
                break

    duration_seconds = total_frames / source.sample_rate
    if stop_reason is None:
        stop_reason = StopReason.END_OF_STREAM

    has_speech = active_detector.has_detected_speech
    keep_audio = has_speech or stop_reason == StopReason.USER_STOPPED
    return RecordingResult(
        pcm_bytes=b"".join(chunks) if keep_audio else b"",
        sample_rate=source.sample_rate,
        duration_seconds=duration_seconds,
        stop_reason=stop_reason,
        has_speech=has_speech,
    )


def encode_pcm16_to_m4a(pcm_bytes: bytes, *, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Encode signed 16-bit mono PCM bytes to AAC in an MP4 (.m4a) container in memory."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % SAMPLE_WIDTH_BYTES)
    if usable <= 0:
        raise AudioCaptureError("Cannot encode empty PCM audio")

    try:
        import av
    except ImportError as exc:
        raise AudioCaptureError(f"PyAV (av) is required to encode AAC audio: {exc}") from exc

    pcm_f32 = np.frombuffer(pcm_bytes[:usable], dtype="<i2").astype(np.float32) / 32768.0
    buf = io.BytesIO()
    try:
        with av.open(buf, mode="w", format="mp4") as container:
            stream = container.add_stream("aac", rate=sample_rate, layout="mono")
            stream.codec_context.bit_rate = AAC_BIT_RATE
            for start in range(0, pcm_f32.size, AAC_FRAME_SAMPLES):
                chunk = pcm_f32[start : start + AAC_FRAME_SAMPLES].reshape(1, -1)
                frame = av.AudioFrame.from_ndarray(chunk, format="fltp", layout="mono")
                frame.sample_rate = sample_rate
                frame.pts = start
                for packet in stream.encode(frame):
                    container.mux(packet)
            for packet in stream.encode(None):
                container.mux(packet)
    except Exception as exc:
        raise AudioCaptureError(f"Failed to encode AAC audio: {exc}") from exc

    encoded = buf.getvalue()
    if not encoded:
        raise AudioCaptureError("AAC encoder produced empty output")
    return encoded


def _join_url(base_url: str, path: str) -> str:
    return f"{base_url.rstrip('/')}/{path.lstrip('/')}"


def check_health(
    base_url: str,
    *,
    timeout: float = 5.0,
    opener: Callable[..., object] = urllib_request.urlopen,
) -> None:
    """Verify `GET /health` returns HTTP 200 with `{\"ok\": true}`."""
    req = urllib_request.Request(_join_url(base_url, "health"), method="GET")
    try:
        with opener(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read()
    except urllib_error.HTTPError as exc:
        raise DictationClientError(
            f"Server error (HTTP {exc.code}).",
            status_code=exc.code,
        ) from exc
    except (urllib_error.URLError, OSError) as exc:
        raise DictationClientError(f"Cannot reach receiver: {exc}") from exc

    if status != 200:
        raise DictationClientError(f"Server error (HTTP {status}).", status_code=status)

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DictationClientError("Unexpected response from receiver.") from exc

    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise DictationClientError("Unexpected response from receiver.")


def is_receiver_healthy(
    base_url: str,
    *,
    timeout: float = 2.0,
    opener: Callable[..., object] = urllib_request.urlopen,
) -> bool:
    """Return True iff `GET /health` succeeds with `{\"ok\": true}`."""
    try:
        check_health(base_url, timeout=timeout, opener=opener)
    except DictationClientError:
        return False
    return True


def dictate_timeout_for_duration(duration_seconds: float | None) -> float:
    """Scale `/dictate` HTTP timeout to clip duration, matching `DictationClient.swift`."""
    if duration_seconds is None or not math.isfinite(duration_seconds) or duration_seconds <= 0:
        return DEFAULT_DICTATE_TIMEOUT
    scaled = DEFAULT_DICTATE_TIMEOUT + duration_seconds * DICTATE_TIMEOUT_PER_AUDIO_SECOND
    return min(MAX_DICTATE_TIMEOUT, max(DEFAULT_DICTATE_TIMEOUT, scaled))


def post_dictate(
    base_url: str,
    token: str,
    audio_bytes: bytes,
    *,
    content_type: str = "audio/mp4",
    timeout: float = MAX_DICTATE_TIMEOUT,
    opener: Callable[..., object] = urllib_request.urlopen,
) -> str:
    """POST audio bytes to `/dictate` matching `DictationClient.swift` and return the transcript."""
    trimmed_token = token.strip()
    if not trimmed_token:
        raise DictationClientError("Missing bearer token.")
    if not audio_bytes:
        raise DictationClientError("Recording is empty.")
    if len(audio_bytes) > MAX_BODY_BYTES:
        mb = len(audio_bytes) / (1024.0 * 1024.0)
        raise DictationClientError(f"Recording too large ({mb:.1f} MB, max 25 MB).")

    req = urllib_request.Request(
        _join_url(base_url, "dictate"),
        data=audio_bytes,
        headers={
            "Authorization": f"Bearer {trimmed_token}",
            "Content-Type": content_type,
        },
        method="POST",
    )
    try:
        with opener(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read()
    except urllib_error.HTTPError as exc:
        raise _map_http_error(exc.code) from exc
    except (urllib_error.URLError, OSError) as exc:
        raise DictationClientError(f"Cannot reach receiver: {exc}") from exc

    if status != 200:
        raise _map_http_error(status)

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DictationClientError("Unexpected response from receiver.") from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
        raise DictationClientError("Unexpected response from receiver.")
    return payload["text"]


def _map_http_error(status_code: int) -> DictationClientError:
    if status_code == 401:
        return DictationClientError(
            "Unauthorized (401). Check your bearer token.",
            status_code=401,
        )
    if status_code == 400:
        return DictationClientError(
            "Server rejected the audio (400).",
            status_code=400,
        )
    if status_code == 413:
        return DictationClientError(
            "Recording too large (413, max 25 MB).",
            status_code=413,
        )
    if status_code == 503:
        return DictationClientError(
            "Transcription failed on receiver (503).",
            status_code=503,
        )
    return DictationClientError(
        f"Server error (HTTP {status_code}).",
        status_code=status_code,
    )
