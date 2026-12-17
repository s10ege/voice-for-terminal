"""Skip test modules that only apply to the Linux terminal tooling."""

from __future__ import annotations

import sys


collect_ignore: list[str] = []

# install.sh is Linux-only until the macOS and Windows installers land.
if sys.platform != "linux":
    collect_ignore.append("test_install_script.py")

# The terminal demo needs termios, which Windows does not have.
if sys.platform == "win32":
    collect_ignore.append("test_demo.py")
