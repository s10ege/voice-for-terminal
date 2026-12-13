"""Configuration loading for VoiceBridge laptop components."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tomllib
from typing import Mapping


DEFAULT_CONFIG_PATH = Path.home() / ".config" / "voicebridge" / "config.toml"
VALID_DEVICES = frozenset({"auto", "cuda", "cpu"})


class ConfigError(ValueError):
    """Raised when VoiceBridge configuration is missing or invalid."""


@dataclass(slots=True)
class Config:
    """Runtime configuration for the receiver and notify helper."""

    token: str = ""
    host: str = "127.0.0.1"
    port: int = 8765
    model_path: str = "large-v3-turbo"
    device: str = "auto"
    compute_type: str = "int8"
    language: str = ""
    initial_prompt: str = ""
    paste_enabled: bool = True
    ntfy_topic_url: str = ""
    ntfy_token: str = ""

    def validate_for_server(self) -> None:
        if not self.token.strip():
            raise ConfigError(
                "Bearer token is required. Set `token` in ~/.config/voicebridge/config.toml "
                "or VOICEBRIDGE_TOKEN in the environment."
            )
        if not (1 <= self.port <= 65535):
            raise ConfigError(f"port must be between 1 and 65535, got {self.port}")
        if self.device not in VALID_DEVICES:
            raise ConfigError(
                f"device must be one of {sorted(VALID_DEVICES)}, got {self.device!r}"
            )
        if not self.model_path.strip():
            raise ConfigError("model_path must not be empty")

    def validate_for_notify(self) -> None:
        url = self.ntfy_topic_url.strip()
        if not url:
            raise ConfigError(
                "ntfy_topic_url is required. Set `ntfy_topic_url` in "
                "~/.config/voicebridge/config.toml or VOICEBRIDGE_NTFY_TOPIC_URL."
            )
        if not (url.startswith("https://") or url.startswith("http://")):
            raise ConfigError(
                f"ntfy_topic_url must start with https:// or http://, got {url!r}"
            )


def _parse_bool(value: str, name: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be a boolean value, got {value!r}")


def _parse_int(value: str, name: str) -> int:
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {value!r}") from exc


def _require_type(data: Mapping[str, object], key: str, expected: type, default: object) -> object:
    if key not in data:
        return default
    value = data[key]
    if expected is int and isinstance(value, bool):
        raise ConfigError(f"Config key {key!r} must be an integer, got bool")
    if not isinstance(value, expected):
        raise ConfigError(
            f"Config key {key!r} must be {expected.__name__}, got {type(value).__name__}"
        )
    return value


def load_config(
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Config:
    """Load configuration from TOML file (if present) and VOICEBRIDGE_* env vars."""
    env_map = os.environ if env is None else env

    explicit = False
    if config_path is not None:
        path = Path(config_path).expanduser()
        explicit = True
    elif env_map.get("VOICEBRIDGE_CONFIG", "").strip():
        path = Path(env_map["VOICEBRIDGE_CONFIG"]).expanduser()
        explicit = True
    else:
        path = DEFAULT_CONFIG_PATH

    raw: dict[str, object] = {}
    if path.exists():
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"Failed to read config file {path}: {exc}") from exc
    elif explicit:
        raise ConfigError(f"Config file not found: {path}")

    cfg = Config(
        token=str(_require_type(raw, "token", str, "")),
        host=str(_require_type(raw, "host", str, "127.0.0.1")),
        port=int(_require_type(raw, "port", int, 8765)),
        model_path=str(_require_type(raw, "model_path", str, "large-v3-turbo")),
        device=str(_require_type(raw, "device", str, "auto")),
        compute_type=str(_require_type(raw, "compute_type", str, "int8")),
        language=str(_require_type(raw, "language", str, "")),
        initial_prompt=str(_require_type(raw, "initial_prompt", str, "")),
        paste_enabled=bool(_require_type(raw, "paste_enabled", bool, True)),
        ntfy_topic_url=str(_require_type(raw, "ntfy_topic_url", str, "")),
        ntfy_token=str(_require_type(raw, "ntfy_token", str, "")),
    )

    if "VOICEBRIDGE_TOKEN" in env_map:
        cfg.token = env_map["VOICEBRIDGE_TOKEN"]
    if "VOICEBRIDGE_HOST" in env_map and env_map["VOICEBRIDGE_HOST"].strip():
        cfg.host = env_map["VOICEBRIDGE_HOST"].strip()
    if "VOICEBRIDGE_PORT" in env_map and env_map["VOICEBRIDGE_PORT"].strip():
        cfg.port = _parse_int(env_map["VOICEBRIDGE_PORT"], "VOICEBRIDGE_PORT")
    if "VOICEBRIDGE_MODEL_PATH" in env_map and env_map["VOICEBRIDGE_MODEL_PATH"].strip():
        cfg.model_path = env_map["VOICEBRIDGE_MODEL_PATH"].strip()
    if "VOICEBRIDGE_DEVICE" in env_map and env_map["VOICEBRIDGE_DEVICE"].strip():
        cfg.device = env_map["VOICEBRIDGE_DEVICE"].strip().lower()
    if "VOICEBRIDGE_COMPUTE_TYPE" in env_map and env_map["VOICEBRIDGE_COMPUTE_TYPE"].strip():
        cfg.compute_type = env_map["VOICEBRIDGE_COMPUTE_TYPE"].strip()
    if "VOICEBRIDGE_LANGUAGE" in env_map:
        cfg.language = env_map["VOICEBRIDGE_LANGUAGE"].strip()
    if "VOICEBRIDGE_INITIAL_PROMPT" in env_map:
        cfg.initial_prompt = env_map["VOICEBRIDGE_INITIAL_PROMPT"]
    if "VOICEBRIDGE_PASTE_ENABLED" in env_map and env_map["VOICEBRIDGE_PASTE_ENABLED"].strip():
        cfg.paste_enabled = _parse_bool(
            env_map["VOICEBRIDGE_PASTE_ENABLED"], "VOICEBRIDGE_PASTE_ENABLED"
        )
    if "VOICEBRIDGE_NTFY_TOPIC_URL" in env_map:
        cfg.ntfy_topic_url = env_map["VOICEBRIDGE_NTFY_TOPIC_URL"].strip()
    if "VOICEBRIDGE_NTFY_TOKEN" in env_map:
        cfg.ntfy_token = env_map["VOICEBRIDGE_NTFY_TOKEN"].strip()

    if cfg.model_path.startswith("~"):
        cfg.model_path = str(Path(cfg.model_path).expanduser())

    return cfg
