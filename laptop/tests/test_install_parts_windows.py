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
        self.env |= {"LOCALAPPDATA": str(self.profile / "Local"), "USERPROFILE": str(self.profile)}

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
                 command or f"try {{ & {quote(self.script)} {flags} }} catch {{ Write-Host ('ERROR: ' + $_); exit 1 }}"],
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


# --- The logon task of another account ----------------------------------------------------------


OTHER_SID = "S-1-5-21-1-2-3-1002"


def fake_task(xml_user: str | None, listed_user: str | None) -> str:
    """The logon task as Windows shows it: the XML has the registered user, the listing often only a name."""
    xml = f"<Task><Principals><Principal><UserId>{xml_user}</UserId></Principal></Principals></Task>"
    export = quote(xml) if xml_user else "throw 'Access is denied.'"
    return (
        f"function Get-CurrentSid {{ '{MY_SID}' }}\n"
        "function Assert-Platform { }\n"
        "function Get-ScheduledTask { [pscustomobject]@{ TaskName = 'voice-for-terminal'; TaskPath = '\\'; "
        f"State = 'Running'; Principal = [pscustomobject]@{{ UserId = {quote(listed_user or '')} }} }} }}\n"
        f"function Export-ScheduledTask {{ {export} }}\n"
        "function Stop-ScheduledTask { Step 'stop' }\n"
        "function Unregister-ScheduledTask { Step 'unregister' }\n"
        "function Install-Uv { Step 'download'; throw 'end of the test' }\n"
        "function Remove-Tree { Step 'remove' }\n"
        "function Test-ReceiverFirewallRule { $false }\n"
    )


@pytest.mark.parametrize("flags", ["", "-Uninstall", "-Uninstall -Purge"])
@pytest.mark.parametrize(
    ("xml_user", "listed_user", "message"),
    [
        (OTHER_SID, "other", "belongs to another account"),
        (None, OTHER_SID, "belongs to another account"),
        (None, None, "Could not read which account"),
        (None, "no-such-account-here", "Could not read which account"),
    ],
    ids=["other", "other-without-xml", "no-owner", "unknown-name"],
)
def test_the_logon_task_of_another_account_is_left_alone(
    installer: Installer, flags: str, xml_user: str | None, listed_user: str | None, message: str
) -> None:
    installer.replace(fake_task(xml_user, listed_user))

    result = installer.run(flags=flags)

    assert result.returncode != 0
    assert message in result.stdout
    assert "nothing was changed" in result.stdout
    assert "Unregister-ScheduledTask -TaskName 'voice-for-terminal'" in result.stdout
    assert installer.steps() == []


@pytest.mark.parametrize(("xml_user", "listed_user"), [(MY_SID, "me"), (None, MY_SID)], ids=["xml", "listing"])
def test_the_logon_task_of_the_same_account_is_upgraded_and_removed(
    installer: Installer, xml_user: str | None, listed_user: str
) -> None:
    installer.replace(fake_task(xml_user, listed_user))

    installer.run()
    assert installer.steps() == ["download"]

    result = installer.run(flags="-Uninstall")
    assert result.returncode == 0
    assert installer.steps() == ["unregister", "stop", "remove"]


def test_an_install_stops_when_windows_hides_the_logon_task(installer: Installer) -> None:
    """A normal window does not list the task of another account, but asking for it by name is refused."""
    installer.replace(
        fake_task(MY_SID, "me")
        + "function Get-ScheduledTask { }\n"
        + "function New-Object { $folder = New-Module -AsCustomObject { function GetTask { "
        "throw [UnauthorizedAccessException]'Access is denied.' } }; $global:folder = $folder; "
        "New-Module -AsCustomObject { function Connect { }; function GetFolder { $global:folder } } }\n"
    )

    result = installer.run()
    assert result.returncode != 0
    assert "Could not read which account" in result.stdout
    assert installer.steps() == []

    # An uninstall cannot reach that task, and still removes this account's own files.
    assert installer.run(flags="-Uninstall").returncode == 0
    assert installer.steps() == ["remove"]


@pytest.mark.skipif(not WINDOWS, reason="needs real Windows accounts")
@pytest.mark.parametrize("name", ["$identity.User.Value", "$identity.Name", "($identity.Name -split '\\\\')[-1]"])
def test_every_way_windows_names_the_current_account_counts_as_the_same(installer: Installer, name: str) -> None:
    installer.replace(
        "$identity = [Security.Principal.WindowsIdentity]::GetCurrent()\n"
        "function Export-ScheduledTask { throw 'Access is denied.' }\n"
        f"function Get-ReceiverTask {{ [pscustomobject]@{{ Principal = [pscustomobject]@{{ UserId = {name} }} }} }}\n"
        "function Assert-Platform { }\n"
        "function Install-Uv { Step 'download'; throw 'end of the test' }\n"
    )

    installer.run()

    assert installer.steps() == ["download"]


# --- The folder of the caller's window ----------------------------------------------------------


@pytest.mark.parametrize("flags", ["", "-Uninstall"])
@pytest.mark.parametrize("ending", ["", "throw 'end of the test'"], ids=["success", "error"])
def test_the_installer_works_the_same_from_any_folder(installer: Installer, flags: str, ending: str) -> None:
    folder = installer.folder / "some project"
    folder.mkdir()
    report = installer.folder / "python.txt"
    code = (
        "import os, sys; lines = [os.getcwd(), os.environ['HF_HOME'], *sys.path]; "
        "open(sys.argv[1], 'w', encoding='utf-8').write('\\n'.join(lines))"
    )
    installer.env.pop("PYTHONSAFEPATH", None)
    installer.env["HF_HOME"] = "my models"
    installer.replace(
        f"function Test-Python {{ & {quote(sys.executable)} -c {quote(code)} {quote(report)}; {ending} }}\n"
        "function Install-Receiver { Test-Python }\nfunction Uninstall-Receiver { Test-Python }"
    )

    result = installer.run(
        f"try {{ & {quote(installer.script)} {flags} }} catch {{ Write-Host \"failed: $_\" }}; "
        "Write-Host \"after: $PWD [$env:PYTHONSAFEPATH] [$env:HF_HOME]\"",
        cwd=folder,
    )

    working_folder, models, *search_path = report.read_text(encoding="utf-8").split("\n")
    assert Path(working_folder).samefile(installer.profile)
    assert Path(models).is_absolute() and Path(models).parent.samefile(folder)
    assert "" not in search_path
    assert not any(Path(entry).samefile(folder) for entry in search_path if Path(entry).exists())
    assert ("failed: end of the test" in result.stdout) == bool(ending)
    (after,) = (line for line in result.stdout.splitlines() if line.startswith("after: "))
    place, settings = after.removeprefix("after: ").split(" [", 1)
    assert Path(place).samefile(folder)
    assert settings == "] [my models]"
