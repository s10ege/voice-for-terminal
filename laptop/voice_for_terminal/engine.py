"""Pick the speech engine, model and device for this computer."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import platform

from voice_for_terminal.config import Config
from voice_for_terminal.transcribe import WhisperTranscriber, cuda_device_count


logger = logging.getLogger(__name__)

FASTER_WHISPER = "faster-whisper"
GPU_MODEL = "large-v3-turbo"
# Default for the processor. The Intel Mac default is still to be measured (small or base).
CPU_MODEL = "small"


@dataclass(frozen=True)
class Facts:
    """What the engine choice needs to know about the computer."""

    system: str  # platform.system(): "Linux", "Darwin" or "Windows"
    machine: str  # "arm64" or "x86_64"
    nvidia_gpu: bool = False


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
    return Facts(
        system=system,
        machine=machine,
        nvidia_gpu=system != "Darwin" and cuda_device_count() > 0,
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
    # Ticket #22 adds the MLX engine for Apple Silicon here.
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
    )
    transcriber.load()
    return transcriber, choice
