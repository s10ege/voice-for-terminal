"""Configuration loading for /voice for terminal laptop components."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
from pathlib import Path
import tomllib
from typing import Mapping

from voice_for_terminal.wordlist import GLOBAL_FILE_NAME


DEFAULT_CONFIG_PATH = Path.home() / ".config" / "voice-for-terminal" / "config.toml"
VALID_DEVICES = frozenset({"auto", "cuda", "cpu"})
VALID_ENGINES = frozenset({"auto", "faster-whisper", "mlx"})
DEFAULT_LAN_PORT = 8766
DEFAULT_NTFY_CLICK_URL = "voice-for-terminal://dictate"


class ConfigError(ValueError):
    """Raised when /voice for terminal configuration is missing or invalid."""


@dataclass(slots=True)
class Config:
    """Runtime configuration for the receiver and notify helper."""

    token: str = ""
    host: str = "127.0.0.1"
    port: int = 8765
    lan_port: int = DEFAULT_LAN_PORT
    engine: str = "auto"
    model: str = ""
    device: str = "auto"
    compute_type: str = "int8"
    language: str = ""
    initial_prompt: str = ""
    paste_enabled: bool = True
    ntfy_topic_url: str = ""
    ntfy_token: str = ""
    ntfy_click_url: str = DEFAULT_NTFY_CLICK_URL
    start_dictation_shortcut: str = ""
    config_path: Path = DEFAULT_CONFIG_PATH

    @property
    def tls_dir(self) -> Path:
        """Directory holding the receiver's self-signed certificate and private key."""
        return self.config_path.parent / "tls"

    @property
    def dictionary_path(self) -> Path:
        """The global word list, next to config.toml."""
        return self.config_path.parent / GLOBAL_FILE_NAME

    def validate_for_server(self) -> None:
        if not self.token.strip():
            raise ConfigError(
                "Bearer token is required. Set `token` in ~/.config/voice-for-terminal/config.toml."
            )
        if not _is_loopback(self.host):
            raise ConfigError(
                f"host must be a loopback address (127.0.0.1 or ::1), got {self.host!r}. "
                f'Set `host = "127.0.0.1"` in {self.config_path}. '
                "Plain HTTP now serves this laptop only; your phone on the same Wi-Fi uses "
                "the HTTPS listener, whose port is set by `lan_port`."
            )
        for key, value in (("port", self.port), ("lan_port", self.lan_port)):
            if not (1 <= value <= 65535):
                raise ConfigError(f"{key} must be between 1 and 65535, got {value}")
        if self.lan_port == self.port:
            raise ConfigError("lan_port must differ from port")
        self.validate_engine()

    def validate_engine(self) -> None:
        if self.engine not in VALID_ENGINES:
            raise ConfigError(
                f"engine must be one of {sorted(VALID_ENGINES)}, got {self.engine!r}"
            )
        if self.device not in VALID_DEVICES:
            raise ConfigError(
                f"device must be one of {sorted(VALID_DEVICES)}, got {self.device!r}"
            )

    def validate_for_notify(self) -> None:
        url = self.ntfy_topic_url.strip()
        if not url:
            raise ConfigError(
                "ntfy_topic_url is required. Set `ntfy_topic_url` in "
                "~/.config/voice-for-terminal/config.toml."
            )
        if not (url.startswith("https://") or url.startswith("http://")):
            raise ConfigError(
                f"ntfy_topic_url must start with https:// or http://, got {url!r}"
            )
        click_url = self.ntfy_click_url.strip()
        if not click_url.isascii():
            raise ConfigError(
                "ntfy_click_url must contain only ASCII characters; percent-encode the rest "
                f"(for example \"Yazı\" as \"Yaz%C4%B1\"), got {click_url!r}"
            )


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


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


def load_config(config_path: str | Path | None = None) -> Config:
    """Load configuration from the TOML file (if present)."""
    explicit = config_path is not None
    path = Path(config_path).expanduser() if explicit else DEFAULT_CONFIG_PATH

    raw: dict[str, object] = {}
    if path.exists():
        try:
            # Some Windows editors put a byte order mark first, which TOML does not allow.
            raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except UnicodeDecodeError as exc:
            raise ConfigError(f"Failed to read config file {path}: it is not UTF-8 text. Save it as UTF-8.") from exc
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"Failed to read config file {path}: {exc}") from exc
    elif explicit:
        raise ConfigError(f"Config file not found: {path}")

    # `model_path` is the older name of `model`, kept so existing config files still load.
    if "model" in raw and "model_path" in raw:
        raise ConfigError("Set only `model`: `model_path` is its older name")
    model_key = "model_path" if "model_path" in raw else "model"

    cfg = Config(
        token=str(_require_type(raw, "token", str, "")),
        host=str(_require_type(raw, "host", str, "127.0.0.1")),
        port=int(_require_type(raw, "port", int, 8765)),
        lan_port=int(_require_type(raw, "lan_port", int, DEFAULT_LAN_PORT)),
        engine=str(_require_type(raw, "engine", str, "auto")),
        model=str(_require_type(raw, model_key, str, "")),
        device=str(_require_type(raw, "device", str, "auto")),
        compute_type=str(_require_type(raw, "compute_type", str, "int8")),
        language=str(_require_type(raw, "language", str, "")),
        initial_prompt=str(_require_type(raw, "initial_prompt", str, "")),
        paste_enabled=bool(_require_type(raw, "paste_enabled", bool, True)),
        ntfy_topic_url=str(_require_type(raw, "ntfy_topic_url", str, "")),
        ntfy_token=str(_require_type(raw, "ntfy_token", str, "")),
        ntfy_click_url=str(_require_type(raw, "ntfy_click_url", str, DEFAULT_NTFY_CLICK_URL)),
        start_dictation_shortcut=str(_require_type(raw, "start_dictation_shortcut", str, "")),
        config_path=path,
    )

    if cfg.model.startswith("~"):
        cfg.model = str(Path(cfg.model).expanduser())

    return cfg
