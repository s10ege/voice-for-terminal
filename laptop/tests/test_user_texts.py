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
    # The Privacy Policy names nothing before this that "it" could stand for.
    assert "macOS calls the Receiver python3 or python3.12" in _read("docs/privacy.md").replace("`", "")


def test_words_land_where_the_cursor_is() -> None:
    readme = _read("README.md")
    top = readme[: readme.index("## Supported Systems")]
    assert top.count("Dictate wherever you type") == 1
    assert top.startswith("# /voice for terminal\n\nDictate wherever you type\n")
    guide = _read("ios/VoiceForTerminal/UI/SetupGuideView.swift")
    for text in (top, guide):
        assert "where your cursor is" in text
        assert "in a terminal, browser, chat, e-mail or document" in text
        assert "GNOME" in text and "KDE Plasma" in text
        assert "runs as administrator" in text


def test_computers_tried_by_hand_are_named() -> None:
    for path in ("README.md", "docs/support.md"):
        text = _read(path)
        assert "tried by hand on a Windows computer and on an Intel Mac with macOS 13" in text, path
        assert "still pending" not in text, path
        assert "not confirmed yet on a real Intel Mac" not in text, path
    assert "Install, Pairing and Dictation work on an Intel Mac with macOS 13" in _read("README.md")
