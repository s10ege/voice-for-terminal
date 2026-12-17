"""Table-driven tests for the speech engine choice."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import faster_whisper
import pytest

from voice_for_terminal.config import Config
from voice_for_terminal.engine import EngineChoice, Facts, choose_engine, load_transcriber
from voice_for_terminal.transcribe import TranscriptionError


APPLE_SILICON = Facts("Darwin", "arm64", macos_major=15, mlx_installed=True)
APPLE_SILICON_VENTURA = Facts("Darwin", "arm64", macos_major=13)
INTEL_MAC = Facts("Darwin", "x86_64", macos_major=13)
LINUX_NVIDIA = Facts("Linux", "x86_64", nvidia_gpu=True)
LINUX_CPU = Facts("Linux", "x86_64")
WINDOWS_NVIDIA = Facts("Windows", "x86_64", nvidia_gpu=True)
WINDOWS_CPU = Facts("Windows", "x86_64")

MLX_TURBO = ("mlx", "mlx-community/whisper-large-v3-turbo", "gpu", "float16")
CUDA_TURBO = ("faster-whisper", "large-v3-turbo", "cuda", "int8")
CPU_SMALL = ("faster-whisper", "small", "cpu", "int8")


@pytest.mark.parametrize(
    ("facts", "overrides", "expected"),
    [
        pytest.param(APPLE_SILICON, {}, MLX_TURBO, id="apple-silicon"),
        pytest.param(
            Facts("Darwin", "arm64", macos_major=14, mlx_installed=True), {}, MLX_TURBO, id="apple-silicon-sonoma"
        ),
        pytest.param(APPLE_SILICON_VENTURA, {}, CPU_SMALL, id="apple-silicon-ventura"),
        pytest.param(Facts("Darwin", "arm64", macos_major=15), {}, CPU_SMALL, id="apple-silicon-without-mlx"),
        pytest.param(INTEL_MAC, {}, CPU_SMALL, id="intel-mac"),
        # Same as before the automatic choice: large-v3-turbo on CUDA with int8.
        pytest.param(LINUX_NVIDIA, {}, CUDA_TURBO, id="linux-nvidia"),
        pytest.param(LINUX_CPU, {}, CPU_SMALL, id="linux-cpu"),
        pytest.param(Facts("Linux", "arm64"), {}, CPU_SMALL, id="linux-arm-cpu"),
        pytest.param(WINDOWS_NVIDIA, {}, CUDA_TURBO, id="windows-nvidia"),
        pytest.param(WINDOWS_CPU, {}, CPU_SMALL, id="windows-cpu"),
        pytest.param(APPLE_SILICON, {"engine": "faster-whisper"}, CPU_SMALL, id="override-engine-faster-whisper"),
        pytest.param(APPLE_SILICON, {"device": "cpu"}, CPU_SMALL, id="override-device-keeps-faster-whisper"),
        pytest.param(LINUX_CPU, {"engine": "mlx"}, MLX_TURBO, id="override-engine-mlx"),
        pytest.param(
            INTEL_MAC, {"model": "base"}, ("faster-whisper", "base", "cpu", "int8"), id="override-model"
        ),
        pytest.param(
            LINUX_NVIDIA, {"model": "medium"}, ("faster-whisper", "medium", "cuda", "int8"), id="override-model-gpu"
        ),
        pytest.param(LINUX_NVIDIA, {"device": "cpu"}, CPU_SMALL, id="override-device-cpu"),
        pytest.param(LINUX_CPU, {"device": "cuda"}, CUDA_TURBO, id="override-device-cuda"),
        pytest.param(
            WINDOWS_NVIDIA,
            {"compute_type": "float16"},
            ("faster-whisper", "large-v3-turbo", "cuda", "float16"),
            id="override-compute-type",
        ),
        pytest.param(
            Facts("Linux", "x86_64", nvidia_gpu=True),
            {"engine": "auto", "model": "large-v3-turbo", "device": "auto", "compute_type": "int8"},
            CUDA_TURBO,
            id="existing-linux-nvidia-config",
        ),
    ],
)
def test_choose_engine(facts: Facts, overrides: dict[str, str], expected: tuple[str, str, str, str]) -> None:
    choice = choose_engine(facts, **overrides)
    assert (choice.engine, choice.model, choice.device, choice.compute_type) == expected


def test_load_transcriber_logs_the_choice(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    loaded: list[tuple[object, dict[str, object]]] = []

    class FakeWhisperModel:
        def __init__(self, model: object, **kwargs: object) -> None:
            loaded.append((model, kwargs))

        def transcribe(self, audio: object, **kwargs: object):
            return iter([SimpleNamespace(text="hello")]), SimpleNamespace()

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisperModel)
    caplog.set_level(logging.INFO, logger="voice_for_terminal.engine")

    _transcriber, choice = load_transcriber(Config(), facts=INTEL_MAC)

    assert choice == EngineChoice("faster-whisper", "small", "cpu", "int8", "no MLX engine for this Mac")
    assert loaded == [("small", {"device": "cpu", "compute_type": "int8"})]
    assert "Speech engine: engine=faster-whisper model=small device=cpu compute_type=int8" in caplog.text


def test_load_transcriber_refuses_mlx_until_it_is_installed() -> None:
    with pytest.raises(TranscriptionError, match="MLX engine is not installed"):
        load_transcriber(Config(engine="mlx"), facts=APPLE_SILICON)
