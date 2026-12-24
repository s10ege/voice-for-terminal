"""Tests for parts of install.ps1 that need no real Receiver, with fake commands around them.

They run in Windows PowerShell 5.1 and PowerShell 7 on Windows, and on Linux where pwsh is installed.
"""

from __future__ import annotations

from collections.abc import Sequence
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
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
        self.reached = tmp_path / "reached"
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


@pytest.mark.parametrize("flags", ["", "-Uninstall", "-Uninstall -Purge"])
def test_install_and_uninstall_stop_when_windows_hides_the_logon_task(installer: Installer, flags: str) -> None:
    """A normal window does not list the task of another account, but asking for it by name is refused."""
    installer.replace(
        fake_task(MY_SID, "me")
        + "function Get-ScheduledTask { }\n"
        + "function New-Object { $folder = New-Module -AsCustomObject { function GetTask { "
        "throw [UnauthorizedAccessException]'Access is denied.' } }; $global:folder = $folder; "
        "New-Module -AsCustomObject { function Connect { }; function GetFolder { $global:folder } } }\n"
    )

    result = installer.run(flags=flags)
    assert result.returncode != 0
    assert "Could not read which account" in result.stdout
    assert "nothing was changed" in result.stdout
    assert installer.steps() == []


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
        "Write-Host \"after: $PWD [$(Test-Path Env:PYTHONSAFEPATH)] [$env:HF_HOME]\"",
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
    assert settings == "False] [my models]"


@pytest.mark.skipif(not WINDOWS, reason="needs Windows paths")
@pytest.mark.parametrize("flags", ["", "-Uninstall", "-Uninstall -Purge"])
@pytest.mark.parametrize("value", [r"\models", r"Z:\models", r"\\example-host\models"])
def test_windows_environment_paths_keep_their_location(installer: Installer, flags: str, value: str) -> None:
    folder = installer.folder / "some project"
    folder.mkdir()
    names = ("HF_HOME", "SSL_CERT_FILE", "SSL_CERT_DIR")
    installer.env.update(dict.fromkeys(names, value))
    report = installer.folder / "paths.json"
    code = (
        "import json, os, sys; "
        f"values = [os.environ[name] for name in {names!r}]; "
        "open(sys.argv[1], 'w', encoding='utf-8').write(json.dumps(values))"
    )
    installer.replace(
        f"function Test-Python {{ & {quote(sys.executable)} -c {quote(code)} {quote(report)} }}\n"
        "function Install-Receiver { Test-Python }\nfunction Uninstall-Receiver { Test-Python }"
    )

    result = installer.run(
        f"& {quote(installer.script)} {flags}; "
        "Write-Host \"after: $env:HF_HOME|$env:SSL_CERT_FILE|$env:SSL_CERT_DIR\"",
        cwd=folder,
    )

    assert result.returncode == 0
    expected = str(Path(folder.anchor) / "models") if value == r"\models" else value
    assert json.loads(report.read_text(encoding="utf-8")) == [expected] * len(names)
    assert f"after: {value}|{value}|{value}" in result.stdout


# --- Programs that write to their error output ---------------------------------------------------


@pytest.mark.parametrize(
    ("program", "expected"),
    [
        ((sys.executable, 0), "done"),
        ((sys.executable, 3), "stopped: it failed"),
        ((None, 0), "stopped: "),
    ],
    ids=["success", "failure", "does-not-start"],
)
def test_the_exit_code_of_a_program_decides_whether_it_failed(
    installer: Installer, program: tuple[str | None, int], expected: str
) -> None:
    """In a hosted PowerShell, Windows PowerShell 5.1 turns the error output of a program into errors."""
    path, exit_code = program
    code = f"import sys; print('progress', file=sys.stderr); sys.exit({exit_code})"
    installer.replace(
        "function Install-Receiver { $global:LASTEXITCODE = 0; "
        f"Invoke-Program 'it failed' {quote(path or installer.folder / 'missing.exe')} @('-c', {quote(code)}); "
        "Write-Host 'done' }"
    )
    script = f"try {{ & {quote(installer.script)} }} catch {{ Write-Host \"stopped: $_\" }}"

    result = installer.run(
        f"$shell = [powershell]::Create(); $null = $shell.AddScript({quote(script)}); $null = $shell.Invoke(); "
        "$shell.Streams.Information | ForEach-Object { Write-Host $_.MessageData }"
    )

    assert result.stdout.startswith(expected)
    assert ("it failed" in result.stdout) == (exit_code != 0)


# --- The Pairing QR code in PowerShell ISE ------------------------------------------------------


@pytest.mark.parametrize(("ise", "expected"), [("$true", "2588"), ("$false", "0393")])
def test_powershell_ise_shows_the_blocks_of_the_pairing_code(installer: Installer, ise: str, expected: str) -> None:
    """ISE reads what a program prints in an old code page; a console shows it without reading it."""
    program = installer.folder / "pair.py"
    program.write_text("print(chr(0x2588))", encoding="ascii")
    installer.replace(
        f"function Test-Ise {{ {ise} }}\n$PairExe = {quote(sys.executable)}\n$ConfigFile = {quote(program)}\n"
        "function Install-Receiver { Show-PairingCode }"
    )
    text = installer.script.read_text(encoding="ascii")
    installer.script.write_text(text.replace("@('--config', $ConfigFile)", "@($ConfigFile)"), encoding="ascii")

    result = installer.run(
        "[Console]::OutputEncoding = [Text.Encoding]::GetEncoding(437); "
        f"$code = \"$(& {quote(installer.script)})\"; "
        "Write-Host ('first {0:x4}, code page {1}' -f [int]$code[0], [Console]::OutputEncoding.CodePage)"
    )

    assert f"first {expected}, code page 437" in result.stdout


# --- Interrupted and failed upgrades ------------------------------------------------------------


def fake_upgrade(installer: Installer, at: str = "", action: str = "", broken: bool = False) -> None:
    """An upgrade of a running Receiver that does `action` at the step `at`; `broken` leaves no working Python."""
    python = installer.folder / ("python.cmd" if WINDOWS else "python.sh")
    python.write_text("@echo 3.12.16\n" if WINDOWS else "#!/bin/sh\necho 3.12.16\n", encoding="ascii")
    python.chmod(0o755)
    facts = "throw 'the Python is missing'" if broken else (
        "[pscustomobject]@{ url = 'http://127.0.0.1:1'; port = 1; lan_port = 2; program = 'receiver'; ntfy_topic_url = '' }"
    )
    installer.replace(
        f"$VenvPython = {quote(python)}\n$global:state = 'Running'\n$global:at = '{at}'\n"
        f"function At($Name) {{ Step $Name; if ($Name -eq $global:at) {{ $global:at = ''; {action} }} }}\n"
        # A file of its own: Windows PowerShell cannot write a log that another program is reading.
        f"function Set-Reached {{ $null = New-Item -Force -ItemType File {quote(installer.reached)} }}\n"
        "function Wait-Here { Set-Reached; Start-Sleep 60 }\n"
        "function Get-ScheduledTask { [pscustomobject]@{ State = $global:state } }\n"
        "function Stop-ScheduledTask { Step 'stop'; $global:state = 'Ready' }\n"
        "function Start-ScheduledTask { At 'start'; $global:state = 'Running' }\n"
        "function Invoke-Program($Failure, $Program, $Arguments) { At ($Arguments[0..1] -join ' ') }\n"
        f"function Get-ReceiverFacts {{ {facts} }}\n"
        "function Read-Host { At 'question'; 'n' }\n"
        "function Get-ReceiverSource { 'laptop' }\n"
        "function Test-NvidiaGpu { $false }\nfunction Test-LanFirewallRule { $false }\nfunction Test-Health { At 'health'; Start-Sleep -Milliseconds 300; $true }\n"
        "function Assert-Platform { }\nfunction Assert-OwnTask { }\nfunction Install-Uv { }\nfunction Initialize-Config { }\n"
        "function Remove-Tree { }\nfunction Select-StartDictationShortcut { }\nfunction Assert-PortsFree { }\n"
        "function Install-PairCommand { 'voice-qr' }\n"
        "function Register-ReceiverTask { }\nfunction Test-TailscaleRoute { $false }\nfunction Show-Reachability { }\n"
    )


def interrupt(installer: Installer) -> str:
    """Run the installer and stop it after `Set-Reached`, the way the console does for Ctrl+C."""
    installer.reached.unlink(missing_ok=True)
    result = installer.run(
        "$shell = [powershell]::Create(); "
        f"$null = $shell.AddScript({quote(f'Get-Content -Raw {quote(installer.script)} | Invoke-Expression')}); "
        "$run = $shell.BeginInvoke(); "
        f"$until = (Get-Date).AddSeconds(40); while (-not $run.IsCompleted -and (Get-Date) -lt $until -and "
        f"-not (Test-Path {quote(installer.reached)})) {{ Start-Sleep -Milliseconds 100 }}; "
        "$shell.Stop(); $shell.Streams.Information | ForEach-Object { Write-Host $_.MessageData }"
    )
    assert installer.reached.exists()
    return result.stdout


@pytest.mark.parametrize(
    ("at", "action"),
    [
        ("pip install", "Wait-Here"),
        ("question", "Wait-Here"),
        ("start", "Wait-Here"),
        # Ctrl+C also reaches the program that runs, which can end before PowerShell itself stops.
        ("pip install", "Set-Reached; throw 'uv ended'"),
    ],
    ids=["packages", "question", "start", "program-ends-first"],
)
def test_an_interrupted_upgrade_starts_the_receiver_again(installer: Installer, at: str, action: str) -> None:
    fake_upgrade(installer, at, action)

    output = interrupt(installer)

    assert installer.steps()[0] == "stop"
    assert installer.steps()[-3:] == [at, "start", "health"]
    assert installer.steps().count("start") == (2 if at == "start" else 1)
    assert output.count("The upgrade was interrupted, but the installed Receiver is running again.") == 1
    assert "Run this installer again to finish the upgrade." in output
    assert "failed" not in output


def test_an_interrupted_upgrade_that_cannot_start_the_receiver_says_what_to_do(installer: Installer) -> None:
    fake_upgrade(installer, "pip install", "Wait-Here", broken=True)

    output = interrupt(installer)

    assert "start" not in installer.steps()
    assert output.count("The Receiver is stopped. Run this installer again to finish the upgrade.") == 1
    assert "error below" not in output


@pytest.mark.parametrize("at", ["pip install", "-m voice_for_terminal.tls", "start"])
def test_a_failed_upgrade_starts_the_receiver_again_once(installer: Installer, at: str) -> None:
    fake_upgrade(installer, at, "throw 'no space left'")

    result = installer.run()

    assert result.returncode != 0
    assert "ERROR: no space left" in result.stdout
    assert installer.steps().count("start") == (2 if at == "start" else 1)
    assert installer.steps().count("health") == 1
    assert result.stdout.count("The upgrade failed, but the installed Receiver is running again.") == 1
    assert "interrupted" not in result.stdout


@pytest.mark.parametrize("action", ["Wait-Here", "throw 'not ready'"], ids=["interrupted", "error"])
def test_waiting_for_readiness_does_not_restart_the_receiver(installer: Installer, action: str) -> None:
    fake_upgrade(installer, "health", action)

    if action == "Wait-Here":
        output = interrupt(installer)
    else:
        result = installer.run()
        assert result.returncode != 0
        assert "ERROR: not ready" in result.stdout
        output = result.stdout

    assert installer.steps().count("stop") == 1
    assert installer.steps().count("start") == 1
    assert installer.steps().count("health") == 1
    assert "The upgrade failed" not in output
    assert "The upgrade was interrupted" not in output
    assert "Trying to start the installed Receiver again" not in output


def test_a_run_after_an_interrupted_package_step_builds_the_environment_again(installer: Installer) -> None:
    fake_upgrade(installer)
    assert installer.run().returncode == 0
    assert "venv --clear" not in installer.steps()

    fake_upgrade(installer, "pip install", "Wait-Here")
    interrupt(installer)
    fake_upgrade(installer)
    for rebuilt in (True, False):
        assert installer.run().returncode == 0
        assert ("venv --clear" in installer.steps()) == rebuilt

    # After an error the running Receiver shows that its environment still works, so it is kept.
    fake_upgrade(installer, "pip install", "throw 'no connection'")
    assert installer.run().returncode != 0
    fake_upgrade(installer)
    assert installer.run().returncode == 0
    assert "venv --clear" not in installer.steps()


def test_a_private_python_that_does_not_run_is_replaced(installer: Installer) -> None:
    fake_upgrade(installer)
    broken = installer.folder / "broken.exe"
    broken.write_bytes(b"half a file")
    broken.chmod(0o755)
    text = installer.script.read_text(encoding="ascii")
    start = "    if ($Help) {\n"
    changes = f"$VenvPython = {quote(broken)}\nfunction Remove-Tree($Path) {{ Step \"remove $(Split-Path -Leaf $Path)\" }}\n"
    installer.script.write_text(text.replace(start, changes + start), encoding="ascii")

    installer.run()

    steps = installer.steps()
    assert steps[steps.index("venv --clear") - 1] == "remove python"


# --- The health check ---------------------------------------------------------------------------


def test_the_health_check_connects_directly_when_a_proxy_is_set(installer: Installer) -> None:
    class Health(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    installer.env = {key: value for key, value in installer.env.items() if key.lower() != "no_proxy"}
    installer.env["http_proxy"] = "http://127.0.0.1:9"  # Nothing listens on port 9.
    installer.replace(
        "function Get-NetTCPConnection { [pscustomobject]@{ OwningProcess = 1 } }\n"
        'function Get-Process { [pscustomobject]@{ Path = "$PythonDir\\python.exe" } }\n'
        f"function Install-Receiver {{ Step ([string](Test-Health {quote(url)} {server.server_address[1]})) }}"
    )

    try:
        result = installer.run()
    finally:
        server.shutdown()
        server.server_close()

    assert result.returncode == 0
    assert installer.steps() == ["True"]


# --- The voice-qr command -----------------------------------------------------------------------


ADD_TO_PATH = "Add this folder to the PATH of your account? [Y/n]"
PLACE_COMMAND = "function Install-Receiver { Write-Host \"to type: $(Install-PairCommand)\" }\n"


def add_pair_program(installer: Installer) -> Path:
    """A stand-in for the pairing program in the virtualenv, which voice-qr is a copy of."""
    program = installer.app_dir / "venv" / "Scripts" / "voice-for-terminal-pair.exe"
    program.parent.mkdir(parents=True)
    program.write_bytes(b"the pairing program")
    return program


def answer_with(answer: str | None) -> str:
    """Windows PowerShell and PowerShell 7 both throw at Read-Host when there is no one to ask."""
    return "" if answer is None else f"function Read-Host($Question) {{ Step $Question; '{answer}' }}\n"


@pytest.mark.parametrize(
    ("answer", "on_path", "steps"),
    [
        ("", False, [ADD_TO_PATH, "added"]),
        ("y", False, [ADD_TO_PATH, "added"]),
        ("n", False, [ADD_TO_PATH]),
        (None, False, []),
        ("n", True, []),
    ],
    ids=["enter", "yes", "no", "no-one-to-ask", "already-on-the-path"],
)
def test_voice_qr_goes_on_the_path_after_a_yes_and_else_the_line_is_shown(
    installer: Installer, answer: str | None, on_path: bool, steps: list[str]
) -> None:
    program = add_pair_program(installer)
    installer.replace(
        answer_with(answer)
        + f"function Get-UserPath {{ 'C:\\other'; if ('{on_path}' -eq 'True') {{ $BinDir }} }}\n"
        + "function Get-PathAddCommand { \"Step 'added'\" }\n"
        + PLACE_COMMAND
    )

    result = installer.run()

    assert result.returncode == 0
    assert installer.steps() == steps
    works = on_path or "added" in steps
    assert ("to type: voice-qr" in result.stdout) is works
    assert ("to type: & '" in result.stdout) is not works
    assert ("  Step 'added'" in result.stdout.splitlines()) is not works
    assert (installer.app_dir / "bin" / "voice-qr.exe").read_bytes() == program.read_bytes()

    program.write_bytes(b"the pairing program after an upgrade")
    assert installer.run().returncode == 0
    assert (installer.app_dir / "bin" / "voice-qr.exe").read_bytes() == program.read_bytes()


def test_a_foreign_voice_qr_is_left_alone(installer: Installer) -> None:
    folder = installer.folder / "other tools"
    folder.mkdir()
    foreign = folder / ("voice-qr.cmd" if WINDOWS else "voice-qr")
    foreign.write_text("@echo mine\n" if WINDOWS else "#!/bin/sh\necho mine\n", encoding="ascii")
    foreign.chmod(0o755)
    before = foreign.read_bytes()
    installer.env["PATH"] = os.pathsep.join([installer.env.get("PATH", os.defpath), str(folder)])
    installer.replace(answer_with("y") + PLACE_COMMAND)

    result = installer.run()

    assert result.returncode == 0
    assert f"{foreign} is not from this installer" in result.stdout
    assert "to type: & '" in result.stdout
    assert installer.steps() == []
    assert not (installer.app_dir / "bin").exists()
    assert foreign.read_bytes() == before


def test_a_failure_with_voice_qr_does_not_stop_the_install(installer: Installer) -> None:
    add_pair_program(installer)
    installer.replace("function Get-UserPath { throw 'no access' }\n" + PLACE_COMMAND)

    result = installer.run()

    assert result.returncode == 0
    assert "Could not set up the command voice-qr: no access" in result.stdout
    assert "to type: & '" in result.stdout


@pytest.mark.skipif(not WINDOWS, reason="needs the Windows registry")
@pytest.mark.parametrize(
    ("before", "kind"),
    [
        (r"%USERPROFILE%\bin;C:\A B\%NOT_SET%;;C:\last", "REG_EXPAND_SZ"),
        (r"C:\100%PATH%\bin;", "REG_SZ"),
        (None, None),
    ],
    ids=["expandable", "plain-text", "no-path"],
)
def test_the_path_of_the_account_changes_by_exactly_one_folder(
    installer: Installer, before: str | None, kind: str | None
) -> None:
    import winreg

    add_pair_program(installer)
    subkey = rf"Software\vft-test-{os.getpid()}"
    bin_dir = str(installer.app_dir / "bin")
    fakes = (
        f"$EnvironmentKey = '{subkey}'\n" + answer_with("y") + PLACE_COMMAND
        + "function Assert-OwnTask { }\nfunction Get-ReceiverTask { }\nfunction Stop-Receiver { }\n"
        "function Remove-TailscaleRoute { $false }\nfunction Test-ReceiverFirewallRule { $false }\n"
    )
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, subkey) as key:
        try:
            if before is not None:
                winreg.SetValueEx(key, "Path", 0, getattr(winreg, kind), before)
            installer.replace(fakes)
            for steps in ([ADD_TO_PATH], []):
                result = installer.run()
                assert "to type: voice-qr" in result.stdout
                assert installer.steps() == steps
                assert winreg.QueryValueEx(key, "Path") == (
                    f"{before};{bin_dir}" if before else bin_dir,
                    getattr(winreg, kind or "REG_EXPAND_SZ"),
                )

            assert installer.run(flags="-Uninstall").returncode == 0
            assert not Path(bin_dir).exists()
            assert winreg.QueryValueEx(key, "Path") == (before or "", getattr(winreg, kind or "REG_EXPAND_SZ"))

            # The line it prints after a no does the same, also when it is run twice.
            add_pair_program(installer)  # The uninstall removed it.
            installer.replace(fakes + answer_with("n"))
            result = installer.run()
            (line,) = (line for line in result.stdout.splitlines() if "SetValue('Path'" in line)
            for _ in range(2):
                assert installer.run(line).returncode == 0
            assert winreg.QueryValueEx(key, "Path")[0] == (f"{before};{bin_dir}" if before else bin_dir)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as account:
                with pytest.raises(FileNotFoundError):
                    winreg.QueryValueEx(account, "voice-qr")
        finally:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subkey)


@pytest.mark.skipif(not WINDOWS, reason="needs Windows programs")
def test_voice_qr_runs_in_powershell_and_cmd_whatever_the_account_name(installer: Installer) -> None:
    from pip._vendor.distlib.scripts import ScriptMaker

    local = installer.folder / "R&D %TEMP% (x)!^" / "Local"
    app_dir = local / "voice-for-terminal" / "app"
    scripts = app_dir / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    (installer.folder / "fake_pair.py").write_text(
        "import sys\ndef main():\n    print('options:', sys.argv[1:])\n    return 3\n", encoding="utf-8"
    )
    maker = ScriptMaker(None, str(scripts))
    maker.executable = sys.executable
    maker.variants = {""}
    maker.make("voice-for-terminal-pair = fake_pair:main")
    installer.env |= {"LOCALAPPDATA": str(local), "PYTHONPATH": str(installer.folder)}
    installer.replace("function Get-UserPath { $BinDir }\n" + PLACE_COMMAND)
    assert "to type: voice-qr" in installer.run().stdout

    env = {**installer.env, "PATH": os.pathsep.join([str(app_dir / "bin"), os.environ["PATH"]])}
    for command in (
        ["cmd.exe", "/d", "/c", "voice-qr", "--config", "a b", "--show-token"],
        [installer.shell, "-NoProfile", "-ExecutionPolicy", "Restricted", "-Command",
         "voice-qr --config 'a b' --show-token; exit $LASTEXITCODE"],
    ):  # fmt: skip
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60, check=False)
        assert "options: ['--config', 'a b', '--show-token']" in result.stdout, result.stderr
        assert result.returncode == 3
