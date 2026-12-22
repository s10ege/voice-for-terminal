"""Entry point of the Windows logon task: runs the Receiver without a console window.

pythonw.exe has no standard streams, so everything written to them goes to a log file instead.
"""

from __future__ import annotations

import argparse
import contextlib
import os
from pathlib import Path
import sys
import traceback


MAX_LOG_BYTES = 5 * 1024 * 1024


def rotate(log_file: Path) -> None:
    """Move a large log aside, keeping one older log."""
    if log_file.exists() and log_file.stat().st_size > MAX_LOG_BYTES:
        os.replace(log_file, log_file.with_name(log_file.name + ".1"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m voice_for_terminal.windows_task")
    parser.add_argument("--log-file", type=Path, required=True)
    args, server_args = parser.parse_known_args(argv)

    args.log_file.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):  # A log that cannot be moved must not stop the Receiver.
        rotate(args.log_file)
    sys.stdout = sys.stderr = open(args.log_file, "a", encoding="utf-8", errors="replace", buffering=1)
    try:
        # Imported late: a missing DLL fails here and has to reach the log.
        from voice_for_terminal.server import main as serve

        return serve(server_args)
    except Exception:
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
