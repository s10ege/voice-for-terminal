"""Skip test modules that only apply to the Linux terminal tooling."""

from __future__ import annotations

import sys


collect_ignore: list[str] = []

# test_install_script.py drives the Linux installer branch on the host's own uname. The
# macOS, uninstall and voice-qr tests fake uname, so they run on Linux and macOS (not Windows).
if sys.platform != "linux":
    collect_ignore.append("test_install_script.py")
if sys.platform == "win32":
    collect_ignore.append("test_install_script_macos.py")
    collect_ignore.append("test_install_voice_qr.py")

# The terminal demo needs termios, which Windows does not have.
if sys.platform == "win32":
    collect_ignore.append("test_demo.py")
