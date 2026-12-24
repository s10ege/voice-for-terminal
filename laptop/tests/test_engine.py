"""Table-driven tests for the speech engine choice."""

from __future__ import annotations

from collections.abc import Iterator
import errno
import gc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import logging
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import wave

import ctranslate2
import faster_whisper
from faster_whisper.tokenizer import Tokenizer
import huggingface_hub
from huggingface_hub.errors import HFValidationError, HfHubHTTPError, LocalEntryNotFoundError, RepositoryNotFoundError
import numpy as np
import pytest

from voice_for_terminal import engine, speed, transcribe
from voice_for_terminal.config import Config, ConfigError
from voice_for_terminal.engine import EngineChoice, Facts, choose_engine, load_transcriber
from voice_for_terminal.speed import SAMPLE_CLIP
from voice_for_terminal.transcribe import AudioDecodeError, TranscriptionError


APPLE_SILICON = Facts("Darwin", "arm64", macos_major=14)
INTEL_MAC = Facts("Darwin", "x86_64", macos_major=15)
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
        pytest.param(Facts("Darwin", "arm64", macos_major=13), {}, CPU_SMALL, id="ventura"),
        pytest.param(APPLE_SILICON, {"engine": "mlx"}, MLX_TURBO, id="explicit-mlx"),
        pytest.param(APPLE_SILICON, {"model": "large-v3-turbo"}, MLX_TURBO, id="large-v3-turbo-name"),
        pytest.param(APPLE_SILICON, {"model": "turbo"}, MLX_TURBO, id="turbo-alias"),
        pytest.param(
            APPLE_SILICON, {"model": "/models/mlx"}, ("mlx", "/models/mlx", "gpu", "float16"), id="local-mlx"
        ),
        pytest.param(INTEL_MAC, {}, CPU_SMALL, id="intel-mac"),
        # Same as before the automatic choice: large-v3-turbo on CUDA with int8.
        pytest.param(LINUX_NVIDIA, {}, CUDA_TURBO, id="linux-nvidia"),
        pytest.param(LINUX_CPU, {}, CPU_SMALL, id="linux-cpu"),
        pytest.param(Facts("Linux", "arm64"), {}, CPU_SMALL, id="linux-arm-cpu"),
        pytest.param(WINDOWS_NVIDIA, {}, CUDA_TURBO, id="windows-nvidia"),
        pytest.param(WINDOWS_CPU, {}, CPU_SMALL, id="windows-cpu"),
        pytest.param(APPLE_SILICON, {"engine": "faster-whisper"}, CPU_SMALL, id="override-engine-faster-whisper"),
        pytest.param(APPLE_SILICON, {"device": "cpu"}, CPU_SMALL, id="override-device-keeps-faster-whisper"),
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


def cuda_oom() -> RuntimeError:
    return RuntimeError("CUDA failed with error out of memory")


class _OomModels:
    """Fake WhisperModel: CUDA loads and/or CUDA inference run out of memory, CPU works."""

    def __init__(self, *, load_oom: bool = False, infer_oom: bool = False) -> None:
        self.load_oom = load_oom
        self.infer_oom = infer_oom
        self.loads: list[tuple[object, str]] = []
        self.runs: list[str] = []
        self.live: list[str] = []
        outer = self

        class Model:
            def __init__(self, model: object, *, device: str, compute_type: str) -> None:
                self.device = device
                outer.loads.append((model, device))
                outer.live_at_load = list(outer.live)
                if device == "cuda" and outer.load_oom:
                    raise cuda_oom()
                if device == "cpu" and "float16" in compute_type:
                    # CTranslate2 rejects these types on a CPU without efficient float16 support.
                    raise ValueError(f"Requested {compute_type} compute type, but the target device does not support it")
                outer.live.append(device)

            def transcribe(self, audio: object, **kwargs: object):
                outer.runs.append(self.device)
                if self.device == "cuda" and outer.infer_oom:
                    raise cuda_oom()
                return iter([SimpleNamespace(text="hello")]), SimpleNamespace()

            def __del__(self) -> None:
                if self.device in outer.live:
                    outer.live.remove(self.device)

        self.model_class = Model


@pytest.fixture
def clip() -> bytes:
    from test_transcribe import _make_aac_m4a_sine

    return _make_aac_m4a_sine(0.5, 16000)


def test_auto_cuda_load_oom_falls_back_to_cpu_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, clip: bytes
) -> None:
    fake = _OomModels(load_oom=True)
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake.model_class)
    caplog.set_level(logging.WARNING, logger="voice_for_terminal.transcribe")

    transcriber, _choice = load_transcriber(Config(), facts=LINUX_NVIDIA)

    assert fake.loads == [("large-v3-turbo", "cuda"), ("small", "cpu")]
    assert "falling back to CPU with model=small" in caplog.text
    assert transcriber.transcribe(clip) == "hello"
    assert fake.runs == ["cpu"]
    assert len(fake.loads) == 2


def test_auto_cuda_load_oom_respects_an_explicit_model(
    monkeypatch: pytest.MonkeyPatch, clip: bytes
) -> None:
    fake = _OomModels(load_oom=True)
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake.model_class)

    load_transcriber(Config(model="medium"), facts=LINUX_NVIDIA)

    assert fake.loads == [("medium", "cuda"), ("medium", "cpu")]


def test_auto_cuda_inference_oom_releases_gpu_model_and_retries_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, clip: bytes
) -> None:
    fake = _OomModels(infer_oom=True)
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake.model_class)
    caplog.set_level(logging.WARNING, logger="voice_for_terminal.transcribe")
    transcriber, _choice = load_transcriber(Config(), facts=LINUX_NVIDIA)

    assert transcriber.transcribe(clip) == "hello"

    assert fake.runs == ["cuda", "cpu"]
    assert fake.loads == [("large-v3-turbo", "cuda"), ("small", "cpu")]
    assert fake.live_at_load == []  # the CUDA model was released before the CPU one loaded
    assert "falling back to CPU with model=small" in caplog.text
    # The next Clip stays on CPU with no further loads or retries.
    assert transcriber.transcribe(clip) == "hello"
    assert fake.runs == ["cuda", "cpu", "cpu"]
    assert len(fake.loads) == 2


def test_auto_cuda_inference_oom_releases_a_gpu_model_held_by_a_reference_cycle(
    monkeypatch: pytest.MonkeyPatch, clip: bytes
) -> None:
    fake = _OomModels(infer_oom=True)

    class CyclicModel(fake.model_class):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, **kwargs)
            # huggingface_hub leaves a cycle like this when it cannot reach the Hub.
            self.cycle = self

    monkeypatch.setattr(faster_whisper, "WhisperModel", CyclicModel)
    transcriber, _choice = load_transcriber(Config(), facts=LINUX_NVIDIA)

    # Without automatic collection, only an explicit release can free the cycle.
    gc.disable()
    try:
        assert transcriber.transcribe(clip) == "hello"
    finally:
        gc.enable()

    assert fake.loads == [("large-v3-turbo", "cuda"), ("small", "cpu")]
    assert fake.live_at_load == []


@pytest.mark.parametrize("compute_type", ["float16", "int8_float16"])
@pytest.mark.parametrize("oom", ["load_oom", "infer_oom"])
def test_auto_cuda_oom_falls_back_from_a_gpu_only_compute_type(
    monkeypatch: pytest.MonkeyPatch, clip: bytes, oom: str, compute_type: str
) -> None:
    fake = _OomModels(**{oom: True})
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake.model_class)

    transcriber, _choice = load_transcriber(Config(compute_type=compute_type), facts=LINUX_NVIDIA)

    assert transcriber.transcribe(clip) == "hello"
    assert fake.loads == [("large-v3-turbo", "cuda"), ("small", "cpu")]


def test_auto_cuda_failing_cpu_retry_surfaces_without_a_second_retry(
    monkeypatch: pytest.MonkeyPatch, clip: bytes
) -> None:
    from voice_for_terminal.transcribe import TranscriptionError

    fake = _OomModels(infer_oom=True)
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake.model_class)
    transcriber, _choice = load_transcriber(Config(), facts=LINUX_NVIDIA)

    def always_oom(self: object, audio: object, **kwargs: object) -> None:
        fake.runs.append(self.device)
        raise cuda_oom()

    monkeypatch.setattr(fake.model_class, "transcribe", always_oom)

    with pytest.raises(TranscriptionError):
        transcriber.transcribe(clip)

    assert fake.runs == ["cuda", "cpu"]
    assert len(fake.loads) == 2


def test_explicit_cuda_load_oom_does_not_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    from voice_for_terminal.transcribe import TranscriptionError

    fake = _OomModels(load_oom=True)
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake.model_class)

    with pytest.raises(TranscriptionError, match="out of memory"):
        load_transcriber(Config(device="cuda"), facts=LINUX_CPU)

    assert fake.loads == [("large-v3-turbo", "cuda")]


def test_explicit_cuda_inference_oom_does_not_fall_back(
    monkeypatch: pytest.MonkeyPatch, clip: bytes
) -> None:
    from voice_for_terminal.transcribe import TranscriptionError

    fake = _OomModels(infer_oom=True)
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake.model_class)
    transcriber, _choice = load_transcriber(Config(device="cuda"), facts=LINUX_CPU)

    with pytest.raises(TranscriptionError, match="out of memory"):
        transcriber.transcribe(clip)

    assert fake.runs == ["cuda"]
    assert len(fake.loads) == 1


def test_auto_cuda_non_oom_error_does_not_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    from voice_for_terminal.transcribe import TranscriptionError

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("libcublas.so not found")

    monkeypatch.setattr(faster_whisper, "WhisperModel", broken)

    with pytest.raises(TranscriptionError, match="libcublas"):
        load_transcriber(Config(), facts=LINUX_NVIDIA)


MISSING_CUBLAS = "Library cublas64_12.dll is not found or cannot be loaded"


@pytest.fixture
def downloaded_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every model is already on disk, under its own name."""
    monkeypatch.setattr(faster_whisper, "download_model", lambda model: model)


@pytest.fixture
def refusing_proxy(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A company proxy that allows no connection to the Hugging Face Hub."""

    class Refuse(BaseHTTPRequestHandler):
        def do_CONNECT(self) -> None:
            self.send_error(407, "Proxy Authentication Required")

        def log_message(self, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Refuse) as proxy:
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        for name in ("HTTPS_PROXY", "https_proxy"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.server_port}")
        for name in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy"):
            monkeypatch.delenv(name, raising=False)
        huggingface_hub.close_session()  # It keeps the proxy it started with.
        yield
        huggingface_hub.close_session()
        proxy.shutdown()


@pytest.mark.usefixtures("refusing_proxy")
@pytest.mark.parametrize("on_disk", ["complete", "incomplete", ""])
@pytest.mark.parametrize(("facts", "model"), [(WINDOWS_CPU, "small"), (WINDOWS_NVIDIA, "large-v3-turbo")])
def test_a_refusing_proxy_matters_only_while_the_model_is_not_on_disk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, facts: Facts, model: str, on_disk: str
) -> None:
    monkeypatch.setattr(huggingface_hub.constants, "HF_HUB_CACHE", str(tmp_path))
    repo = tmp_path / f"models--{faster_whisper.utils._MODELS[model].replace('/', '--')}"
    snapshot = repo / "snapshots" / ("a" * 40)
    if on_disk:
        snapshot.mkdir(parents=True)
        (snapshot / ("model.bin" if on_disk == "complete" else "config.json")).touch()
        (repo / "refs").mkdir()
        (repo / "refs" / "main").write_text("a" * 40, encoding="utf-8")
    loaded: list[str] = []

    def load(model: str, **_kwargs: object) -> None:
        loaded.append(model if Path(model).is_dir() else faster_whisper.download_model(model))

    monkeypatch.setattr(faster_whisper, "WhisperModel", load)

    if on_disk == "complete":
        load_transcriber(Config(), facts=facts)
        assert loaded == [str(snapshot)]
    else:
        with pytest.raises(TranscriptionError, match="407"):
            load_transcriber(Config(), facts=facts)


@pytest.mark.usefixtures("downloaded_models")
@pytest.mark.parametrize("fails_at", ["load", "inference"])
def test_windows_auto_cuda_falls_back_to_cpu_int8_on_any_cuda_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, clip: bytes, fails_at: str
) -> None:
    fake = _OomModels(load_oom=fails_at == "load", infer_oom=fails_at == "inference")
    monkeypatch.setattr(sys.modules[__name__], "cuda_oom", lambda: RuntimeError(MISSING_CUBLAS))
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake.model_class)
    caplog.set_level(logging.WARNING, logger="voice_for_terminal.transcribe")

    transcriber, _choice = load_transcriber(Config(compute_type="float16"), facts=WINDOWS_NVIDIA)

    assert transcriber.transcribe(clip) == "hello"
    assert fake.loads == [("large-v3-turbo", "cuda"), ("small", "cpu")]
    assert f"CUDA failed ({MISSING_CUBLAS}): falling back to CPU" in caplog.text
    assert "compute_type=int8" in caplog.text


@pytest.mark.usefixtures("downloaded_models")
@pytest.mark.parametrize(
    "message",
    [
        "Requested float16 compute type, but the target device or backend do not support efficient float16 computation.",
        "This CTranslate2 package was not compiled with CUDA support",
    ],
)
def test_windows_auto_cuda_falls_back_when_the_gpu_lacks_support(
    monkeypatch: pytest.MonkeyPatch, clip: bytes, message: str
) -> None:
    """CTranslate2 reports these as ValueError, like a bad setting."""
    fake = _OomModels(load_oom=True)
    monkeypatch.setattr(sys.modules[__name__], "cuda_oom", lambda: ValueError(message))
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake.model_class)

    transcriber, _choice = load_transcriber(Config(compute_type="float16"), facts=WINDOWS_NVIDIA)

    assert transcriber.transcribe(clip) == "hello"
    assert fake.loads == [("large-v3-turbo", "cuda"), ("small", "cpu")]


def test_windows_failed_model_download_is_reported_and_keeps_the_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    requested: list[str] = []

    def unreachable(repo_id: str, **kwargs: object) -> str:
        requested.append(repo_id)
        raise ConnectionError("cannot reach huggingface.co")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", unreachable)
    with pytest.raises(TranscriptionError, match="cannot reach huggingface.co"):
        load_transcriber(Config(), facts=WINDOWS_NVIDIA)
    assert requested == ["mobiuslabsgmbh/faster-whisper-large-v3-turbo"]

    fake = _OomModels()
    monkeypatch.setattr(huggingface_hub, "snapshot_download", lambda repo_id, **kwargs: "turbo-folder")
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake.model_class)
    load_transcriber(Config(), facts=WINDOWS_NVIDIA)
    assert fake.loads == [("turbo-folder", "cuda")]


@pytest.mark.usefixtures("downloaded_models")
def test_windows_invalid_language_keeps_the_gpu(monkeypatch: pytest.MonkeyPatch, clip: bytes) -> None:
    fake = _OomModels()

    class CheckingModel(fake.model_class):
        def transcribe(self, audio: object, *, language: str | None, **kwargs: object):
            vocabulary = SimpleNamespace(token_to_id=lambda token: 1)
            Tokenizer(vocabulary, True, task="transcribe", language=language)  # faster-whisper's own check
            return super().transcribe(audio, **kwargs)

    monkeypatch.setattr(faster_whisper, "WhisperModel", CheckingModel)
    transcriber, _choice = load_transcriber(Config(language="turkish"), facts=WINDOWS_NVIDIA)

    with pytest.raises(TranscriptionError, match="not a valid language code"):
        transcriber.transcribe(clip)
    assert transcriber.transcribe(clip, language="tr") == "hello"

    assert fake.loads == [("large-v3-turbo", "cuda")]
    assert fake.runs == ["cuda"]


@pytest.mark.usefixtures("downloaded_models")
def test_windows_invalid_compute_type_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    loads: list[str] = []

    def load(model: str, *, device: str, compute_type: str) -> None:
        loads.append(device)
        ctranslate2.models.Whisper(model, device="cpu", compute_type=compute_type)  # CTranslate2's own check

    monkeypatch.setattr(faster_whisper, "WhisperModel", load)

    with pytest.raises(TranscriptionError, match="Invalid compute type: int9"):
        load_transcriber(Config(compute_type="int9"), facts=WINDOWS_NVIDIA)

    assert loads == ["cuda"]


@pytest.mark.usefixtures("downloaded_models")
@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ({}, "model=large-v3-turbo device=cuda compute_type=float16"),
        ({"load_oom": True}, "model=small device=cpu compute_type=int8"),
        ({"infer_oom": True}, "model=small device=cpu compute_type=int8"),
    ],
    ids=["gpu-works", "fails-on-load", "fails-on-inference"],
)
def test_speed_command_names_the_engine_it_timed(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys: pytest.CaptureFixture[str], failure: dict, expected: str
) -> None:
    monkeypatch.setattr(faster_whisper, "WhisperModel", _OomModels(**failure).model_class)
    monkeypatch.setattr(engine, "detect_facts", lambda: WINDOWS_NVIDIA)
    config_path = tmp_path / "config.toml"
    config_path.write_text('compute_type = "float16"\n', encoding="utf-8")

    assert speed.main(["--config", str(config_path)]) == 0

    output = capsys.readouterr().out
    assert f"Speech engine: engine=faster-whisper {expected} (" in output
    assert ("NVIDIA GPU found" in output) == (not failure)


def test_windows_explicit_cuda_never_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _OomModels(load_oom=True)
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake.model_class)

    with pytest.raises(TranscriptionError):
        load_transcriber(Config(device="cuda"), facts=WINDOWS_NVIDIA)

    assert fake.loads == [("large-v3-turbo", "cuda")]


@pytest.mark.parametrize("facts", [INTEL_MAC, Facts("Darwin", "arm64", macos_major=13), LINUX_CPU])
def test_explicit_mlx_requires_a_supported_mac(facts: Facts) -> None:
    with pytest.raises(ConfigError, match="Apple Silicon"):
        choose_engine(facts, engine="mlx")


def test_explicit_mlx_rejects_faster_whisper_device() -> None:
    with pytest.raises(ConfigError, match="device"):
        choose_engine(APPLE_SILICON, engine="mlx", device="cpu")


@pytest.mark.parametrize("configured", ["", "tr"])
def test_mlx_transcribes_clip_with_per_dictation_language(
    monkeypatch: pytest.MonkeyPatch, configured: str
) -> None:
    loaded: list[tuple[str, str]] = []
    languages: list[str | None] = []

    def transcribe(audio, *, path_or_hf_repo, language, initial_prompt, condition_on_previous_text):
        if language == "invalid":
            raise ValueError("Unsupported language")
        assert path_or_hf_repo == f"/cache/{MLX_TURBO[1]}"
        assert audio.ndim == 1 and audio.dtype == "float32"
        assert initial_prompt == "GitHub"
        assert not condition_on_previous_text
        languages.append(language)
        return {"text": "  merhaba GitHub "}

    holder = SimpleNamespace(get_model=lambda path, dtype: loaded.append((path, dtype)))
    core = SimpleNamespace(float16="fp16", cpu="cpu", default_device=lambda: "gpu")
    monkeypatch.setitem(sys.modules, "mlx.core", core)
    module = SimpleNamespace(ModelHolder=holder, transcribe=transcribe)
    monkeypatch.setitem(sys.modules, "mlx_whisper.transcribe", module)
    monkeypatch.setattr(huggingface_hub, "snapshot_download", lambda model, **kw: f"/cache/{model}")
    receiver, choice = load_transcriber(Config(language=configured, initial_prompt=" GitHub "), APPLE_SILICON)
    assert choice.engine == "mlx"
    assert loaded == [(f"/cache/{MLX_TURBO[1]}", "fp16")]

    clip = SAMPLE_CLIP.read_bytes()
    for language in ("tr", "en", None):
        assert receiver.transcribe(clip, language=language) == "merhaba GitHub"
    assert languages == ["tr", "en", configured or None]
    with pytest.raises(AudioDecodeError):
        receiver.transcribe(b"")
    with pytest.raises(TranscriptionError, match="Unsupported language"):
        receiver.transcribe(clip, language="invalid")


def test_only_automatic_mlx_falls_back_when_loading_fails(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setitem(sys.modules, "mlx.core", None)
    loaded: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(faster_whisper, "WhisperModel", lambda model, **kw: loaded.append((model, kw)))

    _, choice = load_transcriber(Config(), APPLE_SILICON)
    assert choice.engine == "faster-whisper"
    assert loaded == [("small", {"device": "cpu", "compute_type": "int8"})]
    assert "Failed to load MLX" in caplog.text

    with pytest.raises(TranscriptionError, match="Failed to load MLX"):
        load_transcriber(Config(engine="mlx"), APPLE_SILICON)


def _install_fake_mlx(monkeypatch: pytest.MonkeyPatch, calls: list[object]) -> None:
    def transcribe(audio, **kwargs):
        calls.append(audio)
        return {"text": "invented text"}

    core = SimpleNamespace(float16="fp16", cpu="cpu", default_device=lambda: "gpu")
    monkeypatch.setitem(sys.modules, "mlx.core", core)
    module = SimpleNamespace(ModelHolder=SimpleNamespace(get_model=lambda path, dtype: None), transcribe=transcribe)
    monkeypatch.setitem(sys.modules, "mlx_whisper.transcribe", module)
    monkeypatch.setattr(huggingface_hub, "snapshot_download", lambda model, **kw: f"/cache/{model}")


def test_an_interrupted_mlx_download_is_tried_again(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _install_fake_mlx(monkeypatch, [])
    monkeypatch.setattr(transcribe, "_DOWNLOAD_RETRY_SECONDS", 0)
    monkeypatch.setattr(faster_whisper, "WhisperModel", lambda *args, **kw: pytest.fail("the smaller model was loaded"))
    online = iter([False, False, True])

    def download(model: str, *, local_files_only: bool = False) -> str:
        if local_files_only or not next(online):
            raise ConnectionError("connection lost")
        return f"/cache/{model}"

    monkeypatch.setattr(huggingface_hub, "snapshot_download", download)

    _, choice = load_transcriber(Config(), APPLE_SILICON)

    assert choice.engine == "mlx"
    assert caplog.text.count("could not be downloaded (connection lost)") == 2


def test_ctrl_c_reaches_the_mlx_model_download(monkeypatch: pytest.MonkeyPatch) -> None:
    # Python delivers it to the main thread only, and waits at exit for a download on another one.
    _install_fake_mlx(monkeypatch, [])
    threads: list[threading.Thread] = []

    def download(model: str, **kwargs: object) -> str:
        threads.append(threading.current_thread())
        return f"/cache/{model}"

    monkeypatch.setattr(huggingface_hub, "snapshot_download", download)

    load_transcriber(Config(), APPLE_SILICON)

    assert threads == [threading.current_thread()]


def test_an_mlx_model_on_disk_is_used_when_the_download_check_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_mlx(monkeypatch, [])
    monkeypatch.setattr(transcribe.time, "sleep", lambda seconds: pytest.fail("the download was tried again"))

    def download(model: str, *, local_files_only: bool = False) -> str:
        if not local_files_only:
            raise RuntimeError("the proxy refused the connection")
        return f"/cache/{model}"

    monkeypatch.setattr(huggingface_hub, "snapshot_download", download)

    assert load_transcriber(Config(), APPLE_SILICON)[1].engine == "mlx"


@pytest.mark.parametrize(
    ("model", "error"),
    [
        ("example/missing", RepositoryNotFoundError.__new__(RepositoryNotFoundError)),
        ("not a name", HFValidationError()),
        ("medium", ConnectionError("connection lost")),
        ("", OSError(errno.ENOSPC, "No space left on device")),
        ("", RuntimeError("IO Error: No space left on device (os error 28)")),
        ("", PermissionError(errno.EACCES, "Permission denied", "/cache")),
        ("", OSError(errno.EROFS, "Read-only file system", "/cache")),
        ("", NotADirectoryError(errno.ENOTDIR, "Not a directory", "/cache")),
        ("", HfHubHTTPError("Invalid credentials", response=SimpleNamespace(status_code=401, headers={}, request=None))),
    ],
    ids=["missing", "invalid", "faster-whisper-name-offline", "disk-full", "disk-full-in-hf-xet", "no-access",
         "read-only", "not-a-folder", "wrong-hugging-face-token"],
)
def test_a_download_that_cannot_succeed_still_falls_back(
    monkeypatch: pytest.MonkeyPatch, model: str, error: Exception
) -> None:
    _install_fake_mlx(monkeypatch, [])
    monkeypatch.setattr(transcribe.time, "sleep", lambda seconds: pytest.fail("the download was tried again"))
    monkeypatch.setattr(faster_whisper, "WhisperModel", lambda model, **kw: None)

    def download(model: str, **kwargs: object) -> str:
        raise error

    monkeypatch.setattr(huggingface_hub, "snapshot_download", download)

    _, choice = load_transcriber(Config(model=model), APPLE_SILICON)

    assert (choice.engine, choice.model) == ("faster-whisper", "medium" if model == "medium" else "small")


def test_a_missing_mlx_model_in_offline_mode_is_not_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_mlx(monkeypatch, [])
    monkeypatch.setattr(transcribe.time, "sleep", lambda seconds: pytest.fail("the download was tried again"))
    monkeypatch.setattr(huggingface_hub.constants, "HF_HUB_OFFLINE", True)

    def download(model: str, **kwargs: object) -> str:
        raise LocalEntryNotFoundError("outgoing traffic has been disabled")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", download)

    with pytest.raises(transcribe.TranscriptionError, match="outgoing traffic has been disabled"):
        load_transcriber(Config(engine="mlx"), APPLE_SILICON)


def test_mlx_silent_clip_gives_an_empty_transcript_and_pastes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from test_server import _request, running_server
    from test_transcribe import _make_aac_m4a

    calls: list[object] = []
    _install_fake_mlx(monkeypatch, calls)
    mlx, choice = load_transcriber(Config(), APPLE_SILICON)
    assert choice.engine == "mlx"

    headers = {"Authorization": "Bearer test-secret", "Content-Type": "audio/mp4"}
    silence = _make_aac_m4a(np.zeros(16000 * 2, dtype=np.float32), 16000)
    with running_server(transcribe_fn=mlx.transcribe) as (addr, _stub, pasted):
        status, payload = _request(addr, "POST", "/dictate", body=silence, headers=headers)
        assert (status, payload["text"]) == (200, "")
        assert pasted == []
        assert calls == []

        status, _payload = _request(addr, "POST", "/dictate", body=SAMPLE_CLIP.read_bytes(), headers=headers)
        assert status == 200
        assert pasted == ["invented text"]
        assert len(calls) == 1


def test_mlx_gets_the_clip_without_its_long_silences(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[np.ndarray] = []
    _install_fake_mlx(monkeypatch, calls)
    receiver, _choice = load_transcriber(Config(), APPLE_SILICON)
    with wave.open(str(SAMPLE_CLIP), "rb") as sample:
        params = sample.getparams()
        speech = sample.readframes(params.nframes)
    silence = bytes(params.framerate * params.sampwidth * 10)
    clip = io.BytesIO()
    with wave.open(clip, "wb") as out:
        out.setparams(params)
        out.writeframes(silence + speech + silence + speech + silence)

    assert receiver.transcribe(clip.getvalue()) == "invented text"

    [audio] = calls
    # Both spoken parts are kept, and the 30 seconds of silence around them are gone.
    assert params.nframes < audio.size < 2 * params.nframes + 2 * params.framerate


@pytest.mark.parametrize("compute_type", ["float16", "int8_float16"])
def test_mlx_fallback_ignores_a_gpu_only_compute_type(
    monkeypatch: pytest.MonkeyPatch, clip: bytes, compute_type: str
) -> None:
    fake = _OomModels()
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake.model_class)
    monkeypatch.setitem(sys.modules, "mlx.core", None)

    transcriber, choice = load_transcriber(Config(compute_type=compute_type), APPLE_SILICON)

    assert choice.compute_type == "int8"
    assert transcriber.transcribe(clip) == "hello"
    assert fake.loads == [("small", "cpu")]


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("", "small"),
        ("mlx-community/whisper-large-v3-turbo", "small"),
        ("/models/mlx", "small"),
        ("large-v3-turbo", "large-v3-turbo"),
        ("medium", "medium"),
    ],
)
def test_mlx_fallback_always_gets_a_faster_whisper_model(
    monkeypatch: pytest.MonkeyPatch, configured: str, expected: str
) -> None:
    monkeypatch.setitem(sys.modules, "mlx.core", None)
    loaded: list[str] = []
    monkeypatch.setattr(faster_whisper, "WhisperModel", lambda model, **kw: loaded.append(model))

    _, choice = load_transcriber(Config(model=configured), APPLE_SILICON)

    assert choice.engine == "faster-whisper"
    assert loaded == [expected]


def test_mlx_fallback_keeps_a_local_ctranslate2_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    (tmp_path / "model.bin").write_bytes(b"")
    monkeypatch.setitem(sys.modules, "mlx.core", None)
    loaded: list[str] = []
    monkeypatch.setattr(faster_whisper, "WhisperModel", lambda model, **kw: loaded.append(model))

    load_transcriber(Config(model=str(tmp_path)), APPLE_SILICON)

    assert loaded == [str(tmp_path)]
