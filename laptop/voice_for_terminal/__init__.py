"""/voice for terminal laptop receiver package."""

from __future__ import annotations

from collections.abc import MutableMapping
import os
import sys

__all__ = ["__version__"]
__version__ = "0.1.0"


def use_app_model_cache(env: MutableMapping[str, str], platform: str) -> None:
    """On Windows, keep models in the Receiver's own folder, so a full uninstall can remove them.

    A Hugging Face folder the user chose with HF_HOME stays in use and is never removed.
    """
    if platform == "win32" and "HF_HOME" not in env and env.get("LOCALAPPDATA"):
        env["HF_HOME"] = os.path.join(env["LOCALAPPDATA"], "voice-for-terminal", "cache", "huggingface")


# huggingface_hub reads HF_HOME when it is imported, so this has to happen before any engine import.
use_app_model_cache(os.environ, sys.platform)
