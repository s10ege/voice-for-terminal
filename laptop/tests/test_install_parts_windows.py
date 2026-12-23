"""Tests for parts of install.ps1 that need no real Receiver, with fake commands around them.

They run in Windows PowerShell 5.1 and PowerShell 7 on Windows, and on Linux where pwsh is installed.
"""

from __future__ import annotations

from collections.abc import Sequence
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest


INSTALL_SCRIPT = Path(__file__).resolve().parents[2] / "install.ps1"
WINDOWS = sys.platform == "win32"
SHELLS = ["powershell.exe", "pwsh.exe"] if WINDOWS else ["pwsh"]
pytestmark = pytest.mark.skipif(
    sys.platform not in {"win32", "linux"} or not shutil.which(SHELLS[-1]), reason="needs PowerShell"
)
MY_SID = "S-1-5-21-1-2-3-1001"


def quote(value: object) -> str:
    return "'" + str(value).replace("'", "''") + "'"


class Installer:
    """install.ps1 for a throwaway profile, with some of its functions replaced."""

    def __init__(self, tmp_path: Path, shell: str) -> None:
        self.shell = shell
        self.folder = tmp_path
        self.profile = tmp_path / "profile"
        self.app_dir = self.profile / "Local" / "voice-for-terminal" / "app"
        self.app_dir.mkdir(parents=True)
        self.script = tmp_path / "install.ps1"
        self.log = tmp_path / "steps.log"
        self.env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
        self.env |= {"LOCALAPPDATA": str(self.profile / "Local"), "USERPROFILE": str(self.profile), "NO_COLOR": "1"}

    def replace(self, functions: str) -> None:
        """Write the installer with `functions` defined after its own, so they win."""
        start = "    if ($Help) {\n"
        text = INSTALL_SCRIPT.read_text(encoding="ascii")
        assert text.count(start) == 1
        step = f"function Step([string]$Name) {{ Add-Content -LiteralPath {quote(self.log)} -Value $Name }}\n"
        self.script.write_text(text.replace(start, step + functions + "\n" + start), encoding="ascii")

    def run(self, command: str = "", flags: str = "", cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        self.log.unlink(missing_ok=True)
        # A file, not a pipe: a program that outlives the time limit would hold a pipe open.
        output = self.folder / "output.txt"
        with output.open("wb") as file:
            result = subprocess.run(
                [self.shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                 command or f"& {quote(self.script)} {flags}"],
                env=self.env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=file, stderr=subprocess.STDOUT,
                timeout=90, check=False,
            )  # fmt: skip
        text = output.read_text(encoding="utf-8", errors="replace")
        print(text)
        return subprocess.CompletedProcess(result.args, result.returncode, text, "")

    def steps(self) -> Sequence[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []


@pytest.fixture(params=SHELLS)
def installer(tmp_path: Path, request: pytest.FixtureRequest) -> Installer:
    return Installer(tmp_path, shutil.which(request.param) or request.param)


# --- A damaged uv.exe ---------------------------------------------------------------------------


@pytest.mark.parametrize("right_checksum", [True, False])
def test_a_uv_that_does_not_run_is_downloaded_again(installer: Installer, right_checksum: bool) -> None:
    download = installer.folder / "download.zip"
    with zipfile.ZipFile(download, "w") as archive:
        archive.writestr("uv.exe", "the new uv")
        archive.writestr("uvx.exe", "another program")
    checksum = hashlib.sha256(download.read_bytes()).hexdigest() if right_checksum else "0" * 64
    uv = installer.app_dir / "uv" / "uv.exe"
    uv.parent.mkdir()
    uv.write_bytes(b"half a file")
    uv.chmod(0o755)
    installer.replace(
        f"$UvSha256 = '{checksum}'\n"
        f"function Invoke-WebRequest {{ param([switch]$UseBasicParsing, $OutFile, $Uri) Step $Uri; Copy-Item {quote(download)} $OutFile }}\n"
        "function Install-Receiver { Install-Uv }"
    )

    result = installer.run()

    (address,) = installer.steps()
    assert "/astral-sh/uv/releases/download/" in address
    if right_checksum:
        assert result.returncode == 0
        assert uv.read_bytes() == b"the new uv"
        assert [path.name for path in uv.parent.iterdir()] == ["uv.exe"]
    else:
        assert result.returncode != 0
        assert "checksum" in result.stdout
        assert uv.read_bytes() == b"half a file"
