"""Tests for VoiceBridge configuration loading."""

from __future__ import annotations

from pathlib import Path
import pytest

from voicebridge.config import Config, ConfigError, load_config


def test_defaults_when_no_file_or_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("voicebridge.config.DEFAULT_CONFIG_PATH", tmp_path / "missing.toml")
    cfg = load_config(env={})
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 8765
    assert cfg.model_path == "large-v3-turbo"
    assert cfg.device == "auto"
    assert cfg.compute_type == "int8"
    assert cfg.language == ""
    assert cfg.paste_enabled is True
    assert cfg.token == ""
    assert cfg.ntfy_topic_url == ""


def test_loads_toml_and_env_overrides(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '\n'.join(
            [
                'token = "file-token"',
                'host = "127.0.0.1"',
                'port = 9000',
                'model_path = "/models/whisper"',
                'device = "cuda"',
                'compute_type = "int8"',
                'language = "tr"',
                'initial_prompt = "Claude Code"',
                'paste_enabled = true',
                'ntfy_topic_url = "https://ntfy.sh/example-topic"',
                'ntfy_token = "file-ntfy-token"',
            ]
        ),
        encoding="utf-8",
    )

    cfg = load_config(
        config_path=cfg_file,
        env={
            "VOICEBRIDGE_TOKEN": "env-token",
            "VOICEBRIDGE_PORT": "9123",
            "VOICEBRIDGE_LANGUAGE": "",
            "VOICEBRIDGE_PASTE_ENABLED": "false",
        },
    )
    assert cfg.token == "env-token"
    assert cfg.port == 9123
    assert cfg.model_path == "/models/whisper"
    assert cfg.device == "cuda"
    assert cfg.language == ""
    assert cfg.paste_enabled is False
    assert cfg.ntfy_topic_url == "https://ntfy.sh/example-topic"
    assert cfg.ntfy_token == "file-ntfy-token"


def test_explicit_missing_config_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Config file not found"):
        load_config(config_path=tmp_path / "nope.toml", env={})


def test_invalid_toml_raises(tmp_path: Path) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text("port = [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="Failed to read config file"):
        load_config(config_path=bad, env={})


def test_validate_for_server_requires_token_and_valid_port() -> None:
    with pytest.raises(ConfigError, match="Bearer token"):
        Config(token="").validate_for_server()

    with pytest.raises(ConfigError, match="port"):
        Config(token="secret", port=70000).validate_for_server()

    with pytest.raises(ConfigError, match="device"):
        Config(token="secret", device="tpu").validate_for_server()

    Config(token="secret").validate_for_server()


def test_validate_for_notify_requires_http_url() -> None:
    with pytest.raises(ConfigError, match="ntfy_topic_url"):
        Config(ntfy_topic_url="").validate_for_notify()

    with pytest.raises(ConfigError, match="https://"):
        Config(ntfy_topic_url="ftp://ntfy.sh/topic").validate_for_notify()

    Config(ntfy_topic_url="https://ntfy.sh/test-topic").validate_for_notify()
