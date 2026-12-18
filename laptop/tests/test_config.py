"""Tests for /voice for terminal configuration loading."""

from __future__ import annotations

from pathlib import Path
import pytest

from voice_for_terminal.config import Config, ConfigError, load_config


def test_defaults_when_no_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("voice_for_terminal.config.DEFAULT_CONFIG_PATH", tmp_path / "missing.toml")
    cfg = load_config()
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 8765
    assert cfg.engine == "auto"
    assert cfg.model == ""
    assert cfg.device == "auto"
    assert cfg.compute_type == "int8"
    assert cfg.language == ""
    assert cfg.paste_enabled is True
    assert cfg.token == ""
    assert cfg.ntfy_topic_url == ""
    assert cfg.ntfy_click_url == ""


def test_loads_toml(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '\n'.join(
            [
                'token = "file-token"',
                'host = "127.0.0.1"',
                'port = 9000',
                'engine = "faster-whisper"',
                'model = "/models/whisper"',
                'device = "cuda"',
                'compute_type = "int8"',
                'language = "tr"',
                'initial_prompt = "Claude Code"',
                'paste_enabled = false',
                'ntfy_topic_url = "https://ntfy.sh/example-topic"',
                'ntfy_token = "file-ntfy-token"',
                'ntfy_click_url = "shortcuts://run-shortcut?name=%2Fvoice%20for%20terminal"',
            ]
        ),
        encoding="utf-8",
    )

    cfg = load_config(config_path=cfg_file)
    assert cfg.token == "file-token"
    assert cfg.port == 9000
    assert cfg.engine == "faster-whisper"
    assert cfg.model == "/models/whisper"
    assert cfg.device == "cuda"
    assert cfg.language == "tr"
    assert cfg.initial_prompt == "Claude Code"
    assert cfg.paste_enabled is False
    assert cfg.ntfy_topic_url == "https://ntfy.sh/example-topic"
    assert cfg.ntfy_token == "file-ntfy-token"
    assert cfg.ntfy_click_url == "shortcuts://run-shortcut?name=%2Fvoice%20for%20terminal"


def test_model_path_is_read_as_the_older_name_of_model(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('model_path = "large-v3-turbo"\n', encoding="utf-8")
    assert load_config(config_path=cfg_file).model == "large-v3-turbo"

    cfg_file.write_text('model_path = "large-v3-turbo"\nmodel = "small"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="model_path"):
        load_config(config_path=cfg_file)


def test_explicit_missing_config_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Config file not found"):
        load_config(config_path=tmp_path / "nope.toml")


def test_invalid_toml_raises(tmp_path: Path) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text("port = [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="Failed to read config file"):
        load_config(config_path=bad)


def test_validate_for_server_requires_token_and_valid_port() -> None:
    with pytest.raises(ConfigError, match="Bearer token"):
        Config(token="").validate_for_server()

    with pytest.raises(ConfigError, match="port"):
        Config(token="secret", port=70000).validate_for_server()

    with pytest.raises(ConfigError, match="device"):
        Config(token="secret", device="tpu").validate_for_server()

    with pytest.raises(ConfigError, match="engine"):
        Config(token="secret", engine="whisper.cpp").validate_for_server()

    with pytest.raises(ConfigError, match="engine"):
        Config(token="secret", engine="mlx").validate_for_server()

    Config(token="secret").validate_for_server()


def test_shipped_example_config_fails_closed_until_token_is_set() -> None:
    example = Path(__file__).resolve().parents[1] / "config.example.toml"
    cfg = load_config(config_path=example)
    with pytest.raises(ConfigError, match="Bearer token"):
        cfg.validate_for_server()


def test_validate_for_notify_requires_http_url() -> None:
    with pytest.raises(ConfigError, match="ntfy_topic_url"):
        Config(ntfy_topic_url="").validate_for_notify()

    with pytest.raises(ConfigError, match="https://"):
        Config(ntfy_topic_url="ftp://ntfy.sh/topic").validate_for_notify()

    Config(ntfy_topic_url="https://ntfy.sh/test-topic").validate_for_notify()
    Config(
        ntfy_topic_url="https://ntfy.sh/test-topic",
        ntfy_click_url="shortcuts://run-shortcut?name=Yaz%C4%B1",
    ).validate_for_notify()
