"""Local Whisper transcription backed by faster-whisper (CTranslate2)."""

from __future__ import annotations

import ctypes
import glob
import io
import logging
import os
import site
import threading
from typing import Any

import numpy as np


logger = logging.getLogger(__name__)
_CUDA_LIBS_LOADED = False
_CUDA_LIBS_LOCK = threading.Lock()

VAD_FILTER = True
BEAM_SIZE = 5
CONDITION_ON_PREVIOUS_TEXT = False

# Whisper's supported language codes (matches faster_whisper.tokenizer._LANGUAGE_CODES).
WHISPER_LANGUAGES: frozenset[str] = frozenset(
    {
        "af", "am", "ar", "as", "az", "ba", "be", "bg", "bn", "bo",
        "br", "bs", "ca", "cs", "cy", "da", "de", "el", "en", "es",
        "et", "eu", "fa", "fi", "fo", "fr", "gl", "gu", "ha", "haw",
        "he", "hi", "hr", "ht", "hu", "hy", "id", "is", "it", "ja",
        "jw", "ka", "kk", "km", "kn", "ko", "la", "lb", "ln", "lo",
        "lt", "lv", "mg", "mi", "mk", "ml", "mn", "mr", "ms", "mt",
        "my", "ne", "nl", "nn", "no", "oc", "pa", "pl", "ps", "pt",
        "ro", "ru", "sa", "sd", "si", "sk", "sl", "sn", "so", "sq",
        "sr", "su", "sv", "sw", "ta", "te", "tg", "th", "tk", "tl",
        "tr", "tt", "uk", "ur", "uz", "vi", "yi", "yo", "zh", "yue",
    }
)


class AudioDecodeError(ValueError):
    """Raised when uploaded audio bytes are empty or cannot be decoded."""


class UnsupportedLanguageError(ValueError):
    """Raised when a requested Whisper language code is malformed or unsupported."""


class TranscriptionError(RuntimeError):
    """Raised when Whisper fails to load or transcribe decoded audio."""


def normalize_language_code(raw: str) -> str:
    """Validate and normalize a Whisper language code (e.g. 'tr', 'en')."""
    stripped = raw.strip(" \t")
    if not stripped or not stripped.isascii():
        raise UnsupportedLanguageError(f"Unsupported language code: {raw!r}")
    normalized = stripped.lower()
    if normalized not in WHISPER_LANGUAGES:
        raise UnsupportedLanguageError(f"Unsupported language code: {raw!r}")
    return normalized


def _preload_nvidia_libs() -> None:
    """Load venv-installed CUDA/cuDNN shared libraries into global symbol scope.

    When nvidia-cublas-cu12 and nvidia-cudnn-cu12 are installed inside a Python
    virtualenv without system-wide CUDA packages, CTranslate2's dlopen lookup
    needs those libraries preloaded (or on LD_LIBRARY_PATH).
    """
    global _CUDA_LIBS_LOADED
    with _CUDA_LIBS_LOCK:
        if _CUDA_LIBS_LOADED:
            return
        patterns = (
            "nvidia/cublas/lib/libcublasLt.so.*",
            "nvidia/cublas/lib/libcublas.so.*",
            "nvidia/cudnn/lib/libcudnn.so.*",
            "nvidia/cudnn/lib/libcudnn_ops.so.*",
            "nvidia/cudnn/lib/libcudnn_cnn.so.*",
        )
        roots = list(dict.fromkeys(site.getsitepackages()))
        for root in roots:
            for pattern in patterns:
                for path in sorted(glob.glob(os.path.join(root, pattern))):
                    try:
                        ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)
                    except OSError:
                        continue
        _CUDA_LIBS_LOADED = True


def decode_audio_bytes(data: bytes, sampling_rate: int = 16000) -> np.ndarray:
    """Decode raw audio bytes (e.g. audio/mp4 AAC .m4a) into 16 kHz mono float32."""
    if not data:
        raise AudioDecodeError("Empty audio body")

    try:
        import av
    except ImportError as exc:
        raise TranscriptionError(f"PyAV (av) is not installed: {exc}") from exc

    try:
        resampler = av.AudioResampler(
            format="s16",
            layout="mono",
            rate=sampling_rate,
        )
        chunks: list[bytes] = []
        with av.open(io.BytesIO(data), mode="r") as container:
            audio_streams = [s for s in container.streams if s.type == "audio"]
            if not audio_streams:
                raise AudioDecodeError("No audio stream found in payload")
            stream = audio_streams[0]
            for frame in container.decode(stream):
                for resampled in resampler.resample(frame):
                    chunks.append(resampled.to_ndarray().tobytes())
            for resampled in resampler.resample(None):
                chunks.append(resampled.to_ndarray().tobytes())
    except AudioDecodeError:
        raise
    except Exception as exc:  # av raises av.error.* / ValueError / RuntimeError
        raise AudioDecodeError(f"Could not decode audio payload: {exc}") from exc

    raw_pcm = b"".join(chunks)
    if not raw_pcm:
        raise AudioDecodeError("Decoded audio contains no samples")

    return np.frombuffer(raw_pcm, dtype=np.int16).astype(np.float32) / 32768.0


class WhisperTranscriber:
    """Thread-safe local Whisper transcriber using faster-whisper."""

    def __init__(
        self,
        model_path: str = "large-v3-turbo",
        *,
        device: str = "auto",
        compute_type: str = "int8",
        language: str = "",
        initial_prompt: str = "",
    ) -> None:
        self._model_path = model_path
        self._requested_device = device
        self._compute_type = compute_type
        self._language = language.strip() or None
        self._initial_prompt = initial_prompt.strip() or None
        self._model: Any = None
        self._lock = threading.Lock()

    def load(self) -> None:
        """Load the Whisper model into memory/VRAM if not already loaded."""
        with self._lock:
            self._ensure_loaded_unlocked()

    def _ensure_loaded_unlocked(self) -> Any:
        if self._model is not None:
            return self._model

        try:
            if self._requested_device in {"auto", "cuda"}:
                _preload_nvidia_libs()

            import ctranslate2
            from faster_whisper import WhisperModel

            device = self._requested_device
            if device == "auto":
                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"

            logger.info(
                "Loading Whisper model=%s device=%s compute_type=%s",
                self._model_path,
                device,
                self._compute_type,
            )
            self._model = WhisperModel(
                self._model_path,
                device=device,
                compute_type=self._compute_type,
            )
            return self._model
        except Exception as exc:
            raise TranscriptionError(f"Failed to initialize Whisper model: {exc}") from exc

    def transcribe(self, audio_bytes: bytes, *, language: str | None = None) -> str:
        """Decode audio bytes and return the transcribed text."""
        effective_language = (
            self._language if language is None else normalize_language_code(language)
        )
        audio = decode_audio_bytes(audio_bytes)

        with self._lock:
            model = self._ensure_loaded_unlocked()
            try:
                segments, info = model.transcribe(
                    audio,
                    language=effective_language,
                    initial_prompt=self._initial_prompt,
                    vad_filter=VAD_FILTER,
                    beam_size=BEAM_SIZE,
                    condition_on_previous_text=CONDITION_ON_PREVIOUS_TEXT,
                )
                parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
            except Exception as exc:
                raise TranscriptionError(f"Whisper inference failed: {exc}") from exc

        logger.info(
            "Transcribed %.2fs audio (detected_lang=%s prob=%.2f)",
            getattr(info, "duration", 0.0),
            getattr(info, "language", "unknown"),
            getattr(info, "language_probability", 0.0),
        )
        return " ".join(parts).strip()
