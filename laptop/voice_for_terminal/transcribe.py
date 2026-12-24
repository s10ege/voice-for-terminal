"""Local Whisper transcription with faster-whisper or MLX Whisper."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
import contextlib
import ctypes
import errno
import gc
import glob
import importlib
import io
import logging
import os
import site
import sys
import threading
import time
from typing import Any

import numpy as np


logger = logging.getLogger(__name__)
_CUDA_LIBS_LOADED = False
_CUDA_LIBS_LOCK = threading.Lock()

VAD_FILTER = True
BEAM_SIZE = 5
CONDITION_ON_PREVIOUS_TEXT = False
CPU_COMPUTE_TYPE = "int8"
_DOWNLOAD_RETRY_SECONDS = 10.0
_CACHE_FOLDER_ERRORS = frozenset({errno.ENOSPC, errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOTDIR})
# FFmpeg's names of the only containers it may read: .m4a from the app, the demo and the iOS Shortcut,
# .wav for the speed check, .wav and .mp3 for the accuracy benchmark.
AUDIO_CONTAINERS = "mov,wav,mp3"
# 30 minutes for every client; the rest is slack for a recording that stops late. The app stops at 5 minutes.
MAX_CLIP_SECONDS = 1830.0


class AudioDecodeError(ValueError):
    """Raised when uploaded audio bytes are empty or cannot be decoded."""


class AudioTooLongError(AudioDecodeError):
    """Raised when a Clip is longer than the Receiver accepts."""


class TranscriptionError(RuntimeError):
    """Raised when Whisper fails to load or transcribe decoded audio."""


def _add_nvidia_dll_folders(roots: Iterable[str]) -> None:
    """Let CTranslate2 find the CUDA DLLs of the Windows wheels in this process.

    CTranslate2 and cuDNN load their DLLs by name, which searches PATH but not the
    folders given to os.add_dll_directory().
    """
    folders = [path for root in roots for path in sorted(glob.glob(os.path.join(root, "nvidia", "*", "bin")))]
    if not folders:
        return
    os.environ["PATH"] = os.pathsep.join([*folders, os.environ.get("PATH", "")])
    # CTranslate2 looks in CUDA_PATH first, where another cuBLAS may be. A loaded DLL wins over both.
    for name in ("cublasLt64_12.dll", "cublas64_12.dll"):
        for folder in folders:
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                try:
                    ctypes.CDLL(path)
                except OSError as exc:
                    logger.warning("Could not load %s: %s", path, exc)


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
        if sys.platform == "win32":
            _add_nvidia_dll_folders(roots)
        for root in roots:
            for pattern in patterns:
                for path in sorted(glob.glob(os.path.join(root, pattern))):
                    try:
                        ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)
                    except OSError:
                        continue
        _CUDA_LIBS_LOADED = True


def is_cuda_out_of_memory(exc: BaseException) -> bool:
    """True when `exc` is a CUDA/cuBLAS GPU out-of-memory failure."""
    message = str(exc).lower()
    return ("cuda" in message and "out of memory" in message) or "cublas_status_alloc_failed" in message


def is_invalid_setting(exc: BaseException) -> bool:
    """True when `exc` is about a bad setting, such as an unknown language or compute type.

    faster-whisper and CTranslate2 raise ValueError for those, but also for a device or
    compute type this computer does not support, which is a CUDA failure.
    """
    return isinstance(exc, ValueError) and "support" not in str(exc).lower()


def cuda_device_count() -> int:
    """Count the NVIDIA GPUs faster-whisper can use; 0 when CUDA is unavailable."""
    try:
        _preload_nvidia_libs()
        import ctranslate2

        return ctranslate2.get_cuda_device_count()
    except Exception:
        return 0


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
        with av.open(
            io.BytesIO(data), mode="r", container_options={"format_whitelist": AUDIO_CONTAINERS}
        ) as container:
            audio_streams = [s for s in container.streams if s.type == "audio"]
            if not audio_streams:
                raise AudioDecodeError("No audio stream found in payload")
            stream = audio_streams[0]
            seconds = 0.0
            for frame in container.decode(stream):
                # Counted before resampling, which can make a low sample rate many times larger.
                seconds += frame.samples / frame.sample_rate
                if seconds > MAX_CLIP_SECONDS:
                    raise AudioTooLongError("audio is longer than 30 minutes")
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


def _model_behind_proxy(model: str, exc: Exception) -> str | None:
    """The folder of a faster-whisper model on disk when a proxy refused the download check, else None.

    huggingface_hub uses its local copy without internet, but not when a proxy refuses the connection.
    """
    if type(exc).__name__ == "ProxyError":  # Which HTTP library it comes from depends on the version.
        from faster_whisper import download_model

        with contextlib.suppress(Exception):
            folder = download_model(model, local_files_only=True)
            if os.path.isfile(os.path.join(folder, "model.bin")):
                return folder
    return None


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
        cpu_fallback_model: str | None = None,
        cpu_fallback_on_any_error: bool = False,
    ) -> None:
        """`cpu_fallback_model` enables one CPU fallback, with that model, on CUDA out-of-memory.

        `cpu_fallback_on_any_error` extends that fallback to every CUDA failure.
        """
        self.model_path = model_path
        self.fell_back_to_cpu = False
        self._requested_device = device
        self._compute_type = compute_type
        self._language = language.strip() or None
        self._initial_prompt = initial_prompt.strip() or None
        self._cpu_fallback_model = cpu_fallback_model
        self._cpu_fallback_on_any_error = cpu_fallback_on_any_error
        self._model: Any = None
        self._lock = threading.Lock()

    def load(self) -> None:
        """Load the Whisper model into memory/VRAM if not already loaded."""
        with self._lock:
            self._ensure_loaded_unlocked()

    def _cpu_fallback_allowed(self, exc: Exception) -> bool:
        return self._cpu_fallback_model is not None and (
            is_cuda_out_of_memory(exc) or (self._cpu_fallback_on_any_error and not is_invalid_setting(exc))
        )

    def _fall_back_to_cpu_unlocked(self, reason: str) -> None:
        """Release the GPU model and switch to the CPU model, once."""
        logger.warning(
            "CUDA failed (%s): falling back to CPU with model=%s compute_type=%s",
            reason,
            self._cpu_fallback_model,
            CPU_COMPUTE_TYPE,
        )
        # Free the GPU model before the CPU one loads, and never fall back twice.
        self._model = None
        # huggingface_hub can leave the model in a reference cycle when the Hub is unreachable.
        gc.collect()
        self.model_path = self._cpu_fallback_model
        self._requested_device = "cpu"
        self._compute_type = CPU_COMPUTE_TYPE
        self._cpu_fallback_model = None
        self.fell_back_to_cpu = True

    def _ensure_loaded_unlocked(self) -> Any:
        if self._model is not None:
            return self._model

        model_path = self.model_path
        if self._cpu_fallback_on_any_error and self._cpu_fallback_model is not None:
            # Downloaded separately, so a network error never counts as a CUDA failure.
            model_path = self._download_model(model_path)

        try:
            return self._load_model_unlocked(model_path)
        except Exception as exc:
            if not self._cpu_fallback_allowed(exc):
                raise TranscriptionError(f"Failed to initialize Whisper model: {exc}") from exc
            self._fall_back_to_cpu_unlocked(str(exc))
        return self._ensure_loaded_unlocked()

    @staticmethod
    def _download_model(model_path: str) -> str:
        """The local folder of the model, downloaded first when needed."""
        if os.path.isdir(model_path):
            return model_path
        try:
            from faster_whisper import download_model

            try:
                return download_model(model_path)
            except Exception as exc:
                if folder := _model_behind_proxy(model_path, exc):
                    return folder
                raise
        except Exception as exc:
            raise TranscriptionError(f"Failed to download Whisper model {model_path}: {exc}") from exc

    def _load_model_unlocked(self, model_path: str) -> Any:
        if self._requested_device in {"auto", "cuda"}:
            _preload_nvidia_libs()

        import ctranslate2
        from faster_whisper import WhisperModel

        device = self._requested_device
        if device == "auto":
            device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"

        logger.info(
            "Loading Whisper model=%s device=%s compute_type=%s",
            self.model_path,
            device,
            self._compute_type,
        )
        try:
            self._model = WhisperModel(model_path, device=device, compute_type=self._compute_type)
        except Exception as exc:
            folder = _model_behind_proxy(model_path, exc)
            if folder is None:
                raise
            self._model = WhisperModel(folder, device=device, compute_type=self._compute_type)
        return self._model

    def _run_unlocked(
        self, model: Any, audio: np.ndarray, language: str | None, initial_prompt: str | None
    ) -> tuple[list[str], Any]:
        segments, info = model.transcribe(
            audio,
            language=language,
            initial_prompt=initial_prompt,
            vad_filter=VAD_FILTER,
            beam_size=BEAM_SIZE,
            condition_on_previous_text=CONDITION_ON_PREVIOUS_TEXT,
        )
        return [seg.text.strip() for seg in segments if seg.text and seg.text.strip()], info

    def transcribe(
        self, audio_bytes: bytes, *, language: str | None = None, initial_prompt: str | None = None
    ) -> str:
        """Decode audio bytes and return the transcribed text.

        `initial_prompt` replaces the configured one for this Clip only.
        """
        effective_language = self._language if language is None else language
        prompt = self._initial_prompt if initial_prompt is None else initial_prompt.strip() or None
        audio = decode_audio_bytes(audio_bytes)

        with self._lock:
            model = self._ensure_loaded_unlocked()
            try:
                parts, info = self._run_unlocked(model, audio, effective_language, prompt)
            except Exception as exc:
                if not self._cpu_fallback_allowed(exc):
                    raise TranscriptionError(f"Whisper inference failed: {exc}") from exc
                cuda_error = str(exc)
            else:
                cuda_error = None
            if cuda_error is not None:
                # Outside the except block, so the failed traceback no longer holds the GPU model.
                model = None
                self._fall_back_to_cpu_unlocked(cuda_error)
                model = self._ensure_loaded_unlocked()
                try:
                    parts, info = self._run_unlocked(model, audio, effective_language, prompt)
                except Exception as retry_exc:
                    raise TranscriptionError(f"Whisper inference failed: {retry_exc}") from retry_exc

        logger.info(
            "Transcribed %.2fs audio (detected_lang=%s prob=%.2f)",
            getattr(info, "duration", 0.0),
            getattr(info, "language", "unknown"),
            getattr(info, "language_probability", 0.0),
        )
        return " ".join(parts).strip()


def _keep_speech(audio: np.ndarray) -> np.ndarray:
    """Keep only the speech found by faster-whisper's default voice activity detection."""
    from faster_whisper.vad import get_speech_timestamps

    return np.concatenate([audio[:0], *(audio[c["start"] : c["end"]] for c in get_speech_timestamps(audio))])


def _download_mlx_model(model: str) -> str:
    """The local folder of the model. A download that stops is tried again, because it is no fault of MLX."""
    from huggingface_hub import constants, snapshot_download
    from huggingface_hub.errors import HFValidationError, RepositoryNotFoundError

    if os.path.isdir(model):
        return model
    while True:
        try:
            return snapshot_download(model)
        except (HFValidationError, RepositoryNotFoundError):
            raise
        except Exception as exc:
            with contextlib.suppress(Exception):
                return snapshot_download(model, local_files_only=True)
            # Without a "/" it is a faster-whisper name. Waiting does not help in offline mode, with a wrong
            # Hugging Face token, or with a cache folder that is full or cannot be written; hf_xet reports a
            # full disk in the text only.
            if (
                "/" not in model
                or constants.HF_HUB_OFFLINE
                or getattr(getattr(exc, "response", None), "status_code", None) == 401
                or getattr(exc, "errno", None) in _CACHE_FOLDER_ERRORS
                or "No space left on device" in str(exc)
            ):
                raise
            logger.warning(
                "The speech model could not be downloaded (%s). Trying again in %.0f seconds.",
                exc, _DOWNLOAD_RETRY_SECONDS,
            )
        time.sleep(_DOWNLOAD_RETRY_SECONDS)


class MLXTranscriber:
    """Transcribe Clips with MLX Whisper's process-wide model cache."""

    # MLX streams belong to their thread. Keep loading and inference on the
    # same thread even though the Receiver handles each Dictation on a new one.
    _worker = ThreadPoolExecutor(max_workers=1)

    def __init__(self, model_path: str, *, language: str = "", initial_prompt: str = "") -> None:
        self._model_path = model_path
        self._language = language.strip() or None
        self._initial_prompt = initial_prompt.strip() or None
        try:
            # A broken MLX is noticed before the download, which runs on this thread so that Ctrl+C stops it.
            self._worker.submit(importlib.import_module, "mlx_whisper.transcribe").result()
            self._model_path = _download_mlx_model(model_path)
            self._transcribe, self.device = self._worker.submit(self._load).result()
        except Exception as exc:
            raise TranscriptionError(f"Failed to load MLX Whisper model {model_path}: {exc}") from exc

    def _load(self) -> tuple[Callable[..., dict[str, Any]], str]:
        from mlx.core import cpu, default_device, float16
        from mlx_whisper.transcribe import ModelHolder, transcribe

        # Populate the same cache transcribe() uses before /health becomes ready.
        ModelHolder.get_model(self._model_path, float16)
        return transcribe, "cpu" if default_device() == cpu else "gpu"

    def transcribe(
        self, audio_bytes: bytes, *, language: str | None = None, initial_prompt: str | None = None
    ) -> str:
        # MLX Whisper has no vad_filter and invents text from silence. Apply the
        # same voice activity detection faster-whisper uses and skip silent Clips.
        audio = _keep_speech(decode_audio_bytes(audio_bytes))
        if not audio.size:
            logger.info("No speech detected in Clip; skipping MLX transcription")
            return ""
        try:
            result = self._worker.submit(
                self._transcribe,
                audio,
                path_or_hf_repo=self._model_path,
                language=self._language if language is None else language,
                initial_prompt=self._initial_prompt if initial_prompt is None else initial_prompt.strip() or None,
                condition_on_previous_text=CONDITION_ON_PREVIOUS_TEXT,
            ).result()
            return result["text"].strip()
        except Exception as exc:
            raise TranscriptionError(f"MLX Whisper inference failed: {exc}") from exc
