"""Check what the README, the documentation and the Setup Guide tell people."""

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def _read(path: str) -> str:
    return (_ROOT / path).read_text(encoding="utf-8")


def test_macos_permission_entry_is_explained() -> None:
    for path in ("README.md", "docs/support.md", "docs/privacy.md", "ios/VoiceForTerminal/UI/SetupGuideView.swift"):
        text = _read(path).replace("`", "")
        assert "python3 or python3.12" in text, path
        assert "a private copy that only it uses" in text, path
