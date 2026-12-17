"""Pick the speech engine, model and device for this computer."""

from __future__ import annotations

from dataclasses import dataclass
import importlib.util
import logging
import platform

from voice_for_terminal.config import Config
from voice_for_terminal.transcribe import TranscriptionError, WhisperTranscriber, cuda_device_count


logger = logging.getLogger(__name__)

FASTER_WHISPER = "faster-whisper"
MLX = "mlx"
GPU_MODEL = "large-v3-turbo"
MLX_MODEL = "mlx-community/whisper-large-v3-turbo"
# Default for the processor. The Intel Mac default is still to be measured (small or base).
CPU_MODEL = "small"
MLX_MIN_MACOS = 14


@dataclass(frozen=True)
class Facts:
    """What the engine choice needs to know about the computer."""

    system: str  # platform.system(): "Linux", "Darwin" or "Windows"
    machine: str  # "arm64" or "x86_64"
    macos_major: int = 0  # 0 outside macOS
    nvidia_gpu: bool = False
    mlx_installed: bool = False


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
    macos_major = 0
    if system == "Darwin":
        release = platform.mac_ver()[0]
        macos_major = int(release.split(".")[0]) if release else 0
    return Facts(
        system=system,
        machine=machine,
        macos_major=macos_major,
        nvidia_gpu=system != "Darwin" and cuda_device_count() > 0,
        mlx_installed=system == "Darwin" and importlib.util.find_spec("mlx_whisper") is not None,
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
    mlx_capable = (
        facts.system == "Darwin" and facts.machine == "arm64" and facts.macos_major >= MLX_MIN_MACOS
    )
    if engine == MLX:
        return EngineChoice(MLX, model or MLX_MODEL, "gpu", "float16", "engine set in config")
    if engine == "auto" and device == "auto" and mlx_capable and facts.mlx_installed:
        return EngineChoice(
            MLX, model or MLX_MODEL, "gpu", "float16", "Apple Silicon on macOS 14 or newer"
        )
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


def load_transcriber(
    config: Config, facts: Facts | None = None
) -> tuple[WhisperTranscriber, EngineChoice]:
    """Choose the engine for this computer, log the choice and load its model."""
    choice = choose_engine(
        facts if facts is not None else detect_facts(),
        engine=config.engine,
        model=config.model,
        device=config.device,
        compute_type=config.compute_type,
    )
    logger.info("Speech engine: %s", choice.describe())
    if choice.engine == MLX:
        raise TranscriptionError(
            'The MLX engine is not installed in this Receiver. Set engine = "faster-whisper" '
            "or remove the engine setting from config.toml."
        )
    transcriber = WhisperTranscriber(
        model_path=choice.model,
        device=choice.device,
        compute_type=choice.compute_type,
        language=config.language,
        initial_prompt=config.initial_prompt,
    )
    transcriber.load()
    return transcriber, choice
