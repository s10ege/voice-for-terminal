"""Pick the speech engine, model and device for this computer."""

from __future__ import annotations

from dataclasses import dataclass, replace
import logging
from pathlib import Path
import platform

from faster_whisper import available_models

from voice_for_terminal.config import Config, ConfigError
from voice_for_terminal.transcribe import (
    CPU_COMPUTE_TYPE,
    MLXTranscriber,
    TranscriptionError,
    WhisperTranscriber,
    cuda_device_count,
)


logger = logging.getLogger(__name__)

FASTER_WHISPER = "faster-whisper"
MLX = "mlx"
MLX_MODEL = "mlx-community/whisper-large-v3-turbo"
GPU_MODEL = "large-v3-turbo"
# Default for the processor. The Intel Mac default is still to be measured (small or base).
CPU_MODEL = "small"


@dataclass(frozen=True)
class Facts:
    """What the engine choice needs to know about the computer."""

    system: str  # platform.system(): "Linux", "Darwin" or "Windows"
    machine: str  # "arm64" or "x86_64"
    nvidia_gpu: bool = False
    macos_major: int = 0


@dataclass(frozen=True)
class EngineChoice:
    engine: str
    model: str
    device: str
    compute_type: str
    reason: str

    def describe(self) -> str:
        return (
            f"engine={self.engine} model={self.model} device={self.device} "
            f"compute_type={self.compute_type} ({self.reason})"
        )


def detect_facts() -> Facts:
    """Read the facts of the computer this runs on."""
    system = platform.system()
    machine = platform.machine().lower()
    machine = {"aarch64": "arm64", "amd64": "x86_64"}.get(machine, machine)
    major = platform.mac_ver()[0].split(".")[0] if system == "Darwin" else ""
    return Facts(
        system=system,
        machine=machine,
        nvidia_gpu=system != "Darwin" and cuda_device_count() > 0,
        macos_major=int(major) if major.isdecimal() else 0,
    )


def choose_engine(
    facts: Facts,
    *,
    engine: str = "auto",
    model: str = "",
    device: str = "auto",
    compute_type: str = "int8",
) -> EngineChoice:
    """Pick engine, model and device from the computer's facts and the config overrides.

    `device` and `compute_type` are faster-whisper settings: setting `device` keeps
    the automatic choice on faster-whisper.
    """
    model = model.strip()
    supports_mlx = facts.system == "Darwin" and facts.machine == "arm64" and facts.macos_major >= 14
    if engine == MLX or (engine == "auto" and supports_mlx and device == "auto"):
        if not supports_mlx:
            raise ConfigError("MLX requires Apple Silicon and macOS 14 or newer")
        if device != "auto":
            raise ConfigError('MLX requires device = "auto". Use faster-whisper for CPU or CUDA.')
        reason = "engine set in config" if engine == MLX else "Apple Silicon with macOS 14 or newer"
        if model in {"", "turbo", GPU_MODEL}:
            model = MLX_MODEL
        return EngineChoice(MLX, model, "gpu", "float16", reason)

    if device != "auto":
        reason = "device set in config"
    elif facts.nvidia_gpu:
        device, reason = "cuda", "NVIDIA GPU found"
    elif facts.system != "Darwin":
        device, reason = "cpu", "no NVIDIA GPU found"
    elif engine == FASTER_WHISPER:
        device, reason = "cpu", "engine set in config"
    else:
        device, reason = "cpu", "no MLX engine for this Mac"
    default_model = GPU_MODEL if device == "cuda" else CPU_MODEL
    return EngineChoice(FASTER_WHISPER, model or default_model, device, compute_type, reason)


def _faster_whisper_model(model: str) -> str:
    """The configured model if faster-whisper can load it, else the CPU default.

    An MLX repository ID or MLX model directory must never reach faster-whisper.
    """
    model = model.strip()
    if model and (model in available_models() or (Path(model) / "model.bin").is_file()):
        return model
    if model:
        logger.warning("Model %s is not a faster-whisper model; using %s instead.", model, CPU_MODEL)
    return CPU_MODEL


def choice_in_use(transcriber: WhisperTranscriber | MLXTranscriber, choice: EngineChoice) -> EngineChoice:
    """`choice`, corrected if the transcriber fell back to CPU while loading or on a Clip."""
    if isinstance(transcriber, WhisperTranscriber) and transcriber.fell_back_to_cpu:
        return replace(
            choice,
            model=transcriber.model_path,
            device="cpu",
            compute_type=CPU_COMPUTE_TYPE,
            reason="the NVIDIA GPU could not be used",
        )
    return choice


def load_transcriber(
    config: Config, facts: Facts | None = None
) -> tuple[WhisperTranscriber | MLXTranscriber, EngineChoice]:
    """Choose the engine for this computer, log the choice and load its model."""
    facts = facts if facts is not None else detect_facts()
    choice = choose_engine(
        facts,
        engine=config.engine,
        model=config.model,
        device=config.device,
        compute_type=config.compute_type,
    )
    if choice.engine == MLX:
        try:
            mlx = MLXTranscriber(choice.model, language=config.language, initial_prompt=config.initial_prompt)
        except TranscriptionError as exc:
            if config.engine != "auto":
                raise
            logger.warning("%s. Falling back to faster-whisper on CPU.", exc)
            choice = EngineChoice(
                FASTER_WHISPER,
                _faster_whisper_model(config.model),
                "cpu",
                CPU_COMPUTE_TYPE,
                "MLX failed to load",
            )
        else:
            choice = replace(choice, device=mlx.device)
            logger.info("Speech engine: %s", choice.describe())
            return mlx, choice

    logger.info("Speech engine: %s", choice.describe())
    transcriber = WhisperTranscriber(
        model_path=choice.model,
        device=choice.device,
        compute_type=choice.compute_type,
        language=config.language,
        initial_prompt=config.initial_prompt,
        # Only the automatic choice may fall back to CPU; an explicit device = "cuda" must fail.
        cpu_fallback_model=(
            config.model.strip() or CPU_MODEL
            if config.device == "auto" and choice.device == "cuda"
            else None
        ),
        # Windows users have no CUDA setup of their own to repair, so any CUDA failure falls back.
        cpu_fallback_on_any_error=facts.system == "Windows",
    )
    transcriber.load()
    return transcriber, choice
