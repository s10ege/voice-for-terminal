"""Tests for the windowless Windows logon task entry point."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import voice_for_terminal


# pythonw.exe starts Python without standard streams.
NO_CONSOLE = "import sys; sys.stdout = sys.stderr = None; "
RUN_TASK = "from voice_for_terminal.windows_task import main; sys.exit(main(sys.argv[1:]))"


def _run_task(log_file: Path, *args: str, before: str = "") -> int:
    command = [sys.executable, "-c", NO_CONSOLE + before + RUN_TASK, "--log-file", str(log_file), *args]
    return subprocess.run(command, timeout=120, check=False).returncode


def test_receiver_errors_reach_the_log_file_without_a_console(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('token = ""\n', encoding="utf-8")
    log_file = tmp_path / "logs" / "receiver.log"

    assert _run_task(log_file, "--config", str(config)) == 1

    assert "Startup failed: Bearer token is required" in log_file.read_text(encoding="utf-8")


def test_a_receiver_that_cannot_be_imported_leaves_its_traceback_in_the_log(tmp_path: Path) -> None:
    log_file = tmp_path / "receiver.log"

    assert _run_task(log_file, before="sys.modules['voice_for_terminal.server'] = None; ") == 1

    assert "ModuleNotFoundError" in log_file.read_text(encoding="utf-8")


def test_a_large_log_is_rotated_and_a_small_one_is_kept(tmp_path: Path) -> None:
    from voice_for_terminal import windows_task

    log_file = tmp_path / "receiver.log"
    log_file.write_text("small", encoding="utf-8")
    windows_task.rotate(log_file)
    assert log_file.read_text(encoding="utf-8") == "small"

    log_file.write_bytes(b"x" * (windows_task.MAX_LOG_BYTES + 1))
    windows_task.rotate(log_file)
    assert not log_file.exists()
    assert (tmp_path / "receiver.log.1").stat().st_size == windows_task.MAX_LOG_BYTES + 1


def test_windows_models_live_in_the_app_owned_cache() -> None:
    env = {"LOCALAPPDATA": "/data"}
    voice_for_terminal.use_app_model_cache(env, platform="win32")
    assert env["HF_HOME"] == os.path.join("/data", "voice-for-terminal", "cache", "huggingface")

    env = {"LOCALAPPDATA": "/data", "HF_HOME": "/mine"}
    voice_for_terminal.use_app_model_cache(env, platform="win32")
    assert env["HF_HOME"] == "/mine"

    env = {"LOCALAPPDATA": "/data"}
    voice_for_terminal.use_app_model_cache(env, platform="linux")
    assert "HF_HOME" not in env
