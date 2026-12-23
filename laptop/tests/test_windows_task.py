"""Tests for the windowless Windows logon task entry point."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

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


# The Receiver logs 500 lines of about 40 bytes and stops.
CHATTY = """
import logging, voice_for_terminal.server as server
def load_config(**_kwargs):
    for number in range(500):
        logging.info("line %d", number)
    raise server.ConfigError("done")
server.load_config, server.MAX_LOG_BYTES = load_config, 4000
"""


def _check_small_logs(log_file: Path) -> None:
    older = log_file.with_name("receiver.log.1")
    assert log_file.stat().st_size <= 4000
    assert older.stat().st_size <= 4000
    kept = older.read_text(encoding="utf-8") + log_file.read_text(encoding="utf-8")
    assert "Startup failed: done" in kept
    assert all(f"line {number}\n" in kept for number in range(450, 500))


def test_the_log_stays_small_while_the_receiver_runs(tmp_path: Path) -> None:
    log_file = tmp_path / "receiver.log"
    assert _run_task(log_file, before=CHATTY) == 1
    _check_small_logs(log_file)


@pytest.mark.skipif(sys.platform != "darwin", reason="launchd hands the Receiver an open log file on macOS only")
def test_the_log_stays_small_when_launchd_opened_it(tmp_path: Path) -> None:
    log_file = tmp_path / "receiver.log"
    with open(log_file, "ab") as stderr:
        command = [sys.executable, "-c", CHATTY + "raise SystemExit(server.main([]))"]
        assert subprocess.run(command, stderr=stderr, timeout=120, check=False).returncode == 1
    _check_small_logs(log_file)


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
