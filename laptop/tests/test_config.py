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
    assert cfg.ntfy_click_url == "voice-for-terminal://dictate"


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
                'ntfy_click_url = "voice-for-terminal://dictate?source=ntfy"',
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
    assert cfg.ntfy_click_url == "voice-for-terminal://dictate?source=ntfy"


def test_ntfy_click_url_defaults_to_the_app_link_and_empty_opts_out(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('token = "t"\n', encoding="utf-8")
    assert load_config(config_path=cfg_file).ntfy_click_url == "voice-for-terminal://dictate"

    cfg_file.write_text('token = "t"\nntfy_click_url = ""\n', encoding="utf-8")
    assert load_config(config_path=cfg_file).ntfy_click_url == ""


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


def test_a_byte_order_mark_from_a_windows_editor_is_ignored(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('token = "example"\ninitial_prompt = "Türkçe"\n', encoding="utf-8-sig")
    cfg = load_config(cfg_file)
    assert (cfg.token, cfg.initial_prompt) == ("example", "Türkçe")


@pytest.mark.parametrize("encoding", ["cp1254", "utf-16"])
def test_another_encoding_is_named_as_the_problem(tmp_path: Path, encoding: str) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('token = "example"\ninitial_prompt = "Türkçe"\n', encoding=encoding)
    with pytest.raises(ConfigError, match="Failed to read config file .*Save it as UTF-8"):
        load_config(cfg_file)


def test_validate_for_server_requires_token_and_valid_port() -> None:
    with pytest.raises(ConfigError, match="Bearer token"):
        Config(token="").validate_for_server()

    with pytest.raises(ConfigError, match="port"):
        Config(token="secret", port=70000).validate_for_server()

    with pytest.raises(ConfigError, match="device"):
        Config(token="secret", device="tpu").validate_for_server()

    with pytest.raises(ConfigError, match="engine"):
        Config(token="secret", engine="whisper.cpp").validate_for_server()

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
        ntfy_click_url="voice-for-terminal://dictate?name=Yaz%C4%B1",
    ).validate_for_notify()


def test_lan_port_defaults_to_8766_and_certificate_dir_sits_next_to_the_config(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('token = "t"\n', encoding="utf-8")

    cfg = load_config(config_path=cfg_file)

    assert cfg.lan_port == 8766
    assert cfg.tls_dir == tmp_path / "tls"


def test_lan_port_is_configurable(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('token = "t"\nlan_port = 9443\n', encoding="utf-8")

    assert load_config(config_path=cfg_file).lan_port == 9443


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "::", "example.com"])
def test_plain_http_host_must_be_loopback(host: str) -> None:
    with pytest.raises(ConfigError, match="loopback"):
        Config(token="t", host=host).validate_for_server()


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "::1", "localhost"])
def test_loopback_hosts_are_accepted(host: str) -> None:
    Config(token="t", host=host).validate_for_server()


def test_lan_port_must_be_valid_and_differ_from_the_plain_port() -> None:
    with pytest.raises(ConfigError, match="lan_port"):
        Config(token="t", lan_port=0).validate_for_server()
    with pytest.raises(ConfigError, match="lan_port must differ"):
        Config(token="t", port=9000, lan_port=9000).validate_for_server()
