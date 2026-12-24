"""Tests for the root install.ps1 script.

The lifecycle test installs, upgrades and removes the real Receiver, with its real logon task and
real firewall rules, in the profile of the current user. It runs only on a throwaway CI machine,
where VFT_WINDOWS_INSTALL_E2E is set.
"""

from __future__ import annotations

from collections.abc import Iterator
import contextlib
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import urllib.request
import zipfile

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALL_SCRIPT = REPO_ROOT / "install.ps1"
HEALTH_URL = "http://127.0.0.1:8765/health"
TAILSCALE_URL = "https://laptop.example.ts.net"

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="install.ps1 needs Windows PowerShell")


def test_script_is_ascii_because_windows_powershell_misreads_anything_else() -> None:
    assert INSTALL_SCRIPT.read_bytes().isascii()


def powershell(
    script: str, env: dict[str, str] | None = None, timeout: float = 900, program: str = "powershell.exe"
) -> subprocess.CompletedProcess[str]:
    """Run `script` in Windows PowerShell 5.1, the version every Windows 10 and 11 has."""
    # CI starts pytest from PowerShell 7, whose module path makes 5.1 load the wrong modules.
    env = {key: value for key, value in (env or os.environ).items() if key.upper() != "PSMODULEPATH"}
    return subprocess.run(
        [program, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


@windows_only
def test_windows_older_than_10_is_refused() -> None:
    result = powershell(
        "function Get-CimInstance { [pscustomobject]@{ Version = '6.3.9600' } }; "
        f"& '{INSTALL_SCRIPT}'"
    )

    assert result.returncode != 0
    assert "needs Windows 10 or newer" in result.stdout
    assert "6.3.9600" in result.stdout
    assert "Downloading" not in result.stdout


@windows_only
def test_help_documents_both_uninstall_flags() -> None:
    result = powershell(f"& '{INSTALL_SCRIPT}' -Help")

    assert result.returncode == 0, result.stdout
    assert "-Uninstall  " in result.stdout
    assert "-Uninstall -Purge  " in result.stdout
    plain, purge = result.stdout.split("-Uninstall  ")[1].split("-Uninstall -Purge  ")
    assert "Windows Firewall rules" in plain and "Windows Firewall rules" in purge


@windows_only
@pytest.mark.parametrize("flags", ["-Purge", "-Remove"])
def test_wrong_flags_are_refused_instead_of_installing(flags: str) -> None:
    result = powershell(f"& '{INSTALL_SCRIPT}' {flags}")

    assert result.returncode != 0
    assert "Downloading" not in result.stdout


@windows_only
def test_piping_into_iex_leaves_the_session_as_it_was() -> None:
    """`irm | iex` runs in the user's own session, which has to survive an error unchanged."""
    result = powershell(
        "function Get-CimInstance { [pscustomobject]@{ Version = '6.3.9600' } }; "
        f"try {{ Get-Content -Raw '{INSTALL_SCRIPT}' | Invoke-Expression }} catch {{ }}; "
        "\"alive $ErrorActionPreference [$env:UV_CACHE_DIR$env:PYTHONUTF8] $(Test-Path function:Install-Receiver)\"",
        env={key: value for key, value in os.environ.items() if key not in {"UV_CACHE_DIR", "PYTHONUTF8"}},
    )

    assert "alive Continue [] False" in result.stdout


@windows_only
@pytest.mark.parametrize("account", ["R&D", "R&D %TEMP% (x)!^"])
def test_purge_removes_only_its_own_folders_whatever_the_account_name(tmp_path: Path, account: str) -> None:
    import _winapi

    profile = tmp_path / account
    local = profile / "AppData" / "Local"
    data_dir = local / "voice-for-terminal"
    config_dir = profile / ".config" / "voice-for-terminal"
    sibling = tmp_path / "R"
    linked = tmp_path / "linked"
    for folder in (data_dir / "app", config_dir, sibling, linked):
        folder.mkdir(parents=True)
    for owned_by_user in (sibling / "keep", linked / "keep", profile / "keep"):
        owned_by_user.write_text("owner", encoding="utf-8")
    (config_dir / "config.toml").write_text("", encoding="utf-8")
    _winapi.CreateJunction(str(linked), str(data_dir / "app" / "junction"))
    deep = "\\\\?\\" + os.path.join(data_dir, "app", *["d" * 100] * 3)
    os.makedirs(deep)
    Path(deep, "file").write_text("", encoding="utf-8")

    result = powershell(
        f"function Get-ScheduledTask {{ }}; & '{INSTALL_SCRIPT}' -Uninstall -Purge",
        env={**os.environ, "LOCALAPPDATA": str(local), "USERPROFILE": str(profile)},
    )

    assert result.returncode == 0, result.stdout
    assert not data_dir.exists()
    assert not config_dir.exists()
    for owned_by_user in (sibling / "keep", linked / "keep", profile / "keep"):
        assert owned_by_user.read_text(encoding="utf-8") == "owner"


# --- The Tailscale route, with a fake `tailscale` command ---------------------------------------


REMOVE_ROUTE = "serve --https=443 --set-path=/ off"
FAKE_TAILSCALE = """
import json, sys, time
from pathlib import Path
state_file = Path(__file__).with_name("tailscale.json")
state = json.loads(state_file.read_text())
call = " ".join(sys.argv[1:])
with Path(__file__).with_name("tailscale.log").open("a") as log:
    log.write(call + "\\n")
if call == state.get("hang"):
    time.sleep(120)
if call == state.get("fail"):
    sys.exit("Access is denied.")
if call == "status --json":
    print(json.dumps({"BackendState": state.get("backend", "Running")}))
elif call == "serve status --json":
    print(json.dumps(state["serve"]))
elif call == "serve --https=443 --set-path=/ off":
    for host_port, web in state["serve"]["Web"].items():
        if host_port.endswith(":443"):
            del web["Handlers"]["/"]
    state_file.write_text(json.dumps(state))
else:
    sys.exit("unexpected call: " + call)
"""


class FakeTailscale:
    """A `tailscale` command in `folder` that keeps its Serve configuration in a file."""

    def __init__(self, folder: Path, **state: object) -> None:
        self.log = folder / "tailscale.log"
        self.state_file = folder / "tailscale.json"
        self.state_file.write_text(json.dumps(state), encoding="utf-8")
        (folder / "fake_tailscale.py").write_text(FAKE_TAILSCALE, encoding="utf-8")
        (folder / "tailscale.cmd").write_text(
            f'@"{sys.executable}" -I "{folder / "fake_tailscale.py"}" %*\n', encoding="utf-8"
        )

    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def serve(self) -> dict:
        return json.loads(self.state_file.read_text(encoding="utf-8"))["serve"]


def root_route(proxy: str = "http://127.0.0.1:8765") -> dict:
    return {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {"laptop.example.ts.net:443": {"Handlers": {"/": {"Proxy": proxy}}}},
    }


class InstalledReceiver:
    """A profile with only what the route check needs: a private Python and a config."""

    def __init__(self, tmp_path: Path) -> None:
        profile = tmp_path / "profile"
        local = profile / "AppData" / "Local"
        self.app_dir = local / "voice-for-terminal" / "app"
        self.python = self.app_dir / "venv" / "Scripts" / "python.exe"
        self.config = profile / ".config" / "voice-for-terminal" / "config.toml"
        self.stubs = tmp_path / "stubs"
        for folder in (self.config.parent, self.stubs):
            folder.mkdir(parents=True)
        self.config.write_text('token = "example"\n', encoding="utf-8")
        venv = self.app_dir / "venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
        # The real package, without the dependencies that only the Pairing QR code and certificate need.
        (site_packages,) = venv.rglob("site-packages")
        (site_packages / "receiver.pth").write_text(
            f"{REPO_ROOT / 'laptop'}\n"
            "import sys, unittest.mock as mock; "
            "sys.modules.update({'segno': mock.MagicMock(), 'voice_for_terminal.tls': mock.MagicMock()})\n",
            encoding="utf-8",
        )
        system_root = os.environ.get("SystemRoot", "")
        self.env = {
            **os.environ,
            "LOCALAPPDATA": str(local),
            "USERPROFILE": str(profile),
            "PATH": os.pathsep.join(
                [str(self.stubs), rf"{system_root}\System32", rf"{system_root}\System32\WindowsPowerShell\v1.0"]
            ),
        }

    def uninstall(self, flags: str = "-Uninstall", program: str = "powershell.exe") -> str:
        """Uninstall with the error stream redirected, which Windows PowerShell can turn into errors."""
        result = powershell(
            f"function Get-ScheduledTask {{ }}; & '{INSTALL_SCRIPT}' {flags} 2>&1; 'the uninstall finished'",
            env=self.env,
            timeout=100,
            program=program,
        )
        print(result.stdout)
        assert "the uninstall finished" in result.stdout, result.stdout
        assert "Removed the Receiver" in result.stdout
        assert not self.app_dir.exists()
        assert self.config.exists() == ("-Purge" not in flags)
        return result.stdout


@pytest.fixture
def installed(tmp_path: Path) -> InstalledReceiver:
    return InstalledReceiver(tmp_path)


@windows_only
@pytest.mark.parametrize("program", ["powershell.exe", "pwsh.exe"])
@pytest.mark.parametrize("flags", ["-Uninstall", "-Uninstall -Purge"])
def test_uninstall_removes_only_the_receivers_own_tailscale_route(
    installed: InstalledReceiver, flags: str, program: str
) -> None:
    installed.config.write_text('token = "example"\nport = 9876\n', encoding="utf-8")
    serve = root_route("http://127.0.0.1:9876")
    serve["Web"]["laptop.example.ts.net:443"]["Handlers"]["/other"] = {"Proxy": "http://127.0.0.1:4000"}
    serve["TCP"]["8443"] = {"HTTPS": True}
    serve["Web"]["laptop.example.ts.net:8443"] = {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9876"}}}
    tailscale = FakeTailscale(installed.stubs, serve=serve)

    output = installed.uninstall(flags, shutil.which(program) or program)

    assert "Removed the Tailscale Serve route to this Receiver" in output
    assert REMOVE_ROUTE not in output
    assert "Its Tailscale Serve route may be left" not in output
    assert tailscale.calls() == ["status --json", "serve status --json", REMOVE_ROUTE]
    del serve["Web"]["laptop.example.ts.net:443"]["Handlers"]["/"]
    assert tailscale.serve() == serve


@windows_only
@pytest.mark.parametrize(
    ("state", "message"),
    [
        ({"serve": root_route("http://127.0.0.1:9999")}, "No Tailscale Serve root route points at this Receiver"),
        ({"serve": None}, "No Tailscale Serve root route points at this Receiver"),
        ({"serve": {"Foreground": {"session": root_route()}}}, "runs in the foreground"),
        ({"serve": root_route(), "backend": "Stopped"}, "Tailscale is not running or signed in"),
        ({"serve": root_route(), "backend": "NeedsLogin"}, "Tailscale is not running or signed in"),
    ],
    ids=["other-application", "no-routes", "foreground", "stopped", "signed-out"],
)
def test_uninstall_leaves_other_tailscale_routes_alone(
    installed: InstalledReceiver, state: dict, message: str
) -> None:
    tailscale = FakeTailscale(installed.stubs, **state)

    output = installed.uninstall()

    assert len([line for line in output.splitlines() if "Tailscale" in line]) == 1
    assert message in output
    assert REMOVE_ROUTE not in output
    assert REMOVE_ROUTE not in tailscale.calls()
    assert tailscale.serve() == state["serve"]


@windows_only
def test_uninstall_without_tailscale_says_nothing_about_it(installed: InstalledReceiver) -> None:
    assert "tailscale" not in installed.uninstall("-Uninstall -Purge").lower()


@windows_only
@pytest.mark.parametrize(
    ("call", "failure"),
    [
        ("status --json", "fail"),
        ("status --json", "hang"),
        ("serve status --json", "fail"),
        ("serve status --json", "hang"),
        (REMOVE_ROUTE, "fail"),
        (REMOVE_ROUTE, "hang"),
    ],
)
def test_uninstall_shows_the_command_when_tailscale_fails(
    installed: InstalledReceiver, call: str, failure: str
) -> None:
    tailscale = FakeTailscale(installed.stubs, serve=root_route(), **{failure: call})

    output = installed.uninstall("-Uninstall -Purge")

    assert f"  tailscale {REMOVE_ROUTE}" in output.splitlines()
    assert ("Could not remove" if call == REMOVE_ROUTE else "Could not check") in output
    # PowerShell wraps error messages at the console width.
    assert ("Accessisdenied." if failure == "fail" else "timedout") in "".join(output.split())
    assert "Its Tailscale Serve route may be left" in output
    assert tailscale.calls()[-1] == call
    assert tailscale.serve() == root_route()


@windows_only
@pytest.mark.parametrize("broken", ["no-python", "broken-python", "no-package", "no-config", "broken-config"])
def test_uninstall_shows_the_command_when_the_receiver_is_broken(installed: InstalledReceiver, broken: str) -> None:
    tailscale = FakeTailscale(installed.stubs, serve=root_route())
    if broken == "no-python":
        installed.python.unlink()
    elif broken == "broken-python":
        installed.python.unlink()
        installed.python.write_text("not a program", encoding="utf-8")
    elif broken == "no-package":
        next(installed.app_dir.rglob("receiver.pth")).unlink()
    elif broken == "broken-config":
        installed.config.write_text("port = ", encoding="utf-8")
    elif broken == "no-config":
        installed.config.unlink()

    output = installed.uninstall("-Uninstall -Purge")

    assert f"  tailscale {REMOVE_ROUTE}" in output.splitlines()
    assert ("was not checked" if broken == "no-python" else "Could not check") in output
    assert ("Its Tailscale Serve route may be left" in output) == (broken != "no-python")
    assert REMOVE_ROUTE not in tailscale.calls()
    assert tailscale.serve() == root_route()


@windows_only
def test_purge_after_a_plain_uninstall_does_not_say_the_route_may_be_left(installed: InstalledReceiver) -> None:
    tailscale = FakeTailscale(installed.stubs, serve=root_route())
    assert "Removed the Tailscale Serve route to this Receiver" in installed.uninstall()
    calls = tailscale.calls()

    output = installed.uninstall("-Uninstall -Purge")

    assert "The Receiver's Python is already gone, so its Tailscale Serve route was not checked" in output
    assert f"  tailscale {REMOVE_ROUTE}" in output.splitlines()
    assert "Its Tailscale Serve route may be left" not in output
    assert tailscale.calls() == calls


# --- The whole lifecycle on a throwaway machine -------------------------------------------------


class Machine:
    """The CI machine: runs the installer as its user would and looks at what it left behind."""

    def __init__(self, tmp_path: Path, archive_url: str) -> None:
        self.data_dir = Path(os.environ["LOCALAPPDATA"]) / "voice-for-terminal"
        self.app_dir = self.data_dir / "app"
        self.model_cache = self.data_dir / "cache" / "huggingface"
        self.config_dir = Path.home() / ".config" / "voice-for-terminal"
        self.elevations = tmp_path / "elevations.log"
        self.prompt_log = tmp_path / "prompts.log"
        self.stubs = tmp_path / "stubs"
        self.stubs.mkdir()
        system_root = os.environ["SystemRoot"]
        self.env = {
            **os.environ,
            "VOICE_FOR_TERMINAL_ARCHIVE_URL": archive_url,
            # No Python, git, uv or real Tailscale: only what a fresh Windows has.
            "PATH": os.pathsep.join(
                [str(self.stubs), rf"{system_root}\System32", system_root, rf"{system_root}\System32\WindowsPowerShell\v1.0"]
            ),
        }
        # The logon task does not get this test's environment, so the installer must not either.
        for name in ("HF_HOME", "PYTHONUTF8", "UV_CACHE_DIR"):
            self.env.pop(name, None)

    def install(self, command: str = f"& '{INSTALL_SCRIPT}'", *, answer: str = "", approve: bool = True) -> str:
        """Run the installer; `answer` replies to its question, `approve` to the Windows approval prompt."""
        self.prompt_log.unlink(missing_ok=True)
        elevate = "Microsoft.PowerShell.Management\\Start-Process @args" if approve else (
            "throw 'The operation was canceled by the user.'"
        )
        reply = f"'{answer}'" if answer else "Microsoft.PowerShell.Utility\\Read-Host @args"
        before = (
            f"function Start-Process {{ Add-Content '{self.elevations}' ($args -join ' '); {elevate} }}; "
            f"function Read-Host {{ Add-Content '{self.prompt_log}' ($args -join ' '); {reply} }}; "
        )
        result = powershell(before + command, env=self.env)
        print(result.stdout)
        self.returncode = result.returncode
        return result.stdout

    def elevation_count(self) -> int:
        return len(self.elevations.read_text().splitlines()) if self.elevations.exists() else 0

    def prompts(self) -> list[str]:
        return self.prompt_log.read_text(encoding="utf-8").splitlines() if self.prompt_log.exists() else []

    def stub(self, name: str, content: str) -> None:
        (self.stubs / f"{name}.cmd").write_text(f"@echo off\r\n{content}\r\n", encoding="ascii")

    def query(self, script: str) -> list[dict]:
        result = powershell(f"$ErrorActionPreference = 'Stop'; ConvertTo-Json -Compress -InputObject @({script})")
        assert result.returncode == 0, result.stdout
        return json.loads(result.stdout)

    def task(self) -> dict | None:
        found = self.query(
            "Get-ScheduledTask | Where-Object TaskName -eq 'voice-for-terminal' | ForEach-Object { @{ "
            "State = \"$($_.State)\"; Execute = $_.Actions[0].Execute; Arguments = $_.Actions[0].Arguments; "
            "LogonType = \"$($_.Principal.LogonType)\"; RunLevel = \"$($_.Principal.RunLevel)\"; "
            "Trigger = $_.Triggers[0].CimClass.CimClassName; TriggerUser = $_.Triggers[0].UserId; "
            "TimeLimit = $_.Settings.ExecutionTimeLimit; Battery = -not $_.Settings.DisallowStartIfOnBatteries } }"
        )
        return found[0] if found else None

    def listener(self, port: int) -> dict:
        """The process that answers on `port`, with its window and its console host, if any."""
        found = self.query(
            f"Get-NetTCPConnection -State Listen -LocalPort {port} | ForEach-Object {{ "
            "$process = Get-Process -Id $_.OwningProcess; @{ Id = $process.Id; Path = $process.Path; "
            "Window = [int64]$process.MainWindowHandle; "
            "Consoles = @(Get-CimInstance Win32_Process -Filter \"ParentProcessId=$($process.Id)\" | "
            "Where-Object Name -eq 'conhost.exe').Count } }"
        )
        assert len(found) == 1, found
        return found[0]

    def firewall_rules(self) -> list[dict]:
        """The firewall rules for programs in the Receiver's private folder."""
        return self.query(
            f"Get-NetFirewallApplicationFilter | Where-Object {{ $_.Program -like '{self.app_dir}\\*' }} | "
            "ForEach-Object { $rule = $_ | Get-NetFirewallRule; $ports = $rule | Get-NetFirewallPortFilter; @{ "
            "Program = $_.Program; Action = \"$($rule.Action)\"; Direction = \"$($rule.Direction)\"; "
            "Profile = \"$($rule.Profile)\"; Protocol = $ports.Protocol; LocalPort = \"$($ports.LocalPort)\"; "
            "RemoteAddress = \"$(($rule | Get-NetFirewallAddressFilter).RemoteAddress)\" } }"
        )

    def user_path(self) -> tuple[str, int]:
        """The PATH of this account as the registry has it, with its type."""
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return winreg.QueryValueEx(key, "Path")

    def voice_qr(self) -> list[str]:
        """What voice-qr prints in a new cmd window and in a new PowerShell window."""
        path = os.pathsep.join([self.env["PATH"], os.path.expandvars(self.user_path()[0])])
        shells = (
            ["cmd.exe", "/d", "/c", "voice-qr", "--show-token"],
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Restricted", "-Command", "voice-qr --show-token"],
        )
        return [
            subprocess.run(
                command, env={**self.env, "PATH": path, "PYTHONUTF8": "1"}, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", errors="replace", timeout=60, check=True,
            ).stdout
            for command in shells
        ]  # fmt: skip

    def identity(self) -> dict[str, bytes]:
        """Everything a paired iPhone depends on: config (with the token), certificate and key."""
        return {path.name: path.read_bytes() for path in self.config_dir.rglob("*") if path.is_file()}


def healthy() -> bool:
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # Never ask a proxy for this computer.
    try:
        with direct.open(HEALTH_URL, timeout=2) as response:
            return json.load(response) == {"ok": True}
    except (OSError, ValueError):
        return False


def wait_until(condition, seconds: float = 90) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.5)
    return False


@contextlib.contextmanager
def serve(address: tuple[str, int], handler) -> Iterator[int]:
    server = ThreadingHTTPServer(address, handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


class StaleReceiver(BaseHTTPRequestHandler):
    """Another process that already answers /health on the Receiver's port."""

    def do_GET(self) -> None:
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


def build_archive(folder: Path) -> None:
    """The archive GitHub serves for the repository, with a tiny default model to keep CI quick.

    Next to it, broken.zip downloads fine but cannot be installed.
    """
    tracked = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "laptop"], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    with zipfile.ZipFile(folder / "main.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for name in tracked:
            data = (REPO_ROOT / name).read_bytes()
            if name == "laptop/config.example.toml":
                assert data.count(b'\nmodel = ""') == 1
                data = data.replace(b'\nmodel = ""', b'\nmodel = "tiny.en"')
            archive.writestr(f"voice-for-terminal-main/{name}", data)
    with zipfile.ZipFile(folder / "broken.zip", "w") as archive:
        archive.writestr("voice-for-terminal-main/laptop/pyproject.toml", "not a package")


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    site = tmp_path / "site"
    site.mkdir()
    build_archive(site)
    with serve(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(site))) as port:
        machine = Machine(tmp_path, f"http://127.0.0.1:{port}/main.zip")
        cached_models = Path(os.environ.get("HF_HOME", "")) / "hub"
        if os.environ.get("HF_HOME") and cached_models.is_dir():
            shutil.copytree(cached_models, machine.model_cache / "hub")
        yield machine
        print((machine.data_dir / "logs" / "receiver.log").read_text(encoding="utf-8", errors="replace")
              if (machine.data_dir / "logs" / "receiver.log").exists() else "no Receiver log")
        machine.install(f"& '{INSTALL_SCRIPT}' -Uninstall -Purge")


def assert_warned_before_start(output: str) -> None:
    """The warning about Windows' own prompt comes before the port opens, and again in the summary."""
    warning = "do not click Allow"
    assert output.count(warning) == 2
    assert output.index(warning) < output.index("Starting the Receiver") < output.rindex(warning)


@windows_only
@pytest.mark.skipif("VFT_WINDOWS_INSTALL_E2E" not in os.environ, reason="changes the real user profile")
def test_install_upgrade_uninstall_and_purge(machine: Machine) -> None:
    path_before = machine.user_path()
    # A first install the way the README says, with nobody there to answer questions.
    output = machine.install(f"Get-Content -Raw '{INSTALL_SCRIPT}' | Invoke-Expression")
    assert machine.returncode == 0
    assert "No NVIDIA GPU found" in output
    assert re.search(r"Expected speed: about [\d.]+ s per typical Dictation", output)
    assert "\u2588" in output, "the Pairing QR code is missing"
    assert "-Uninstall" in output and "-Uninstall -Purge" in output
    assert machine.elevation_count() == 0
    assert "TCP port 8766" in output and "UDP port 5353" in output
    (command,) = (line for line in output.splitlines() if "New-NetFirewallRule" in line)
    for opening in ("-Protocol TCP -LocalPort 8766", "-Protocol UDP -LocalPort 5353"):
        assert f"{opening} -Profile Private -RemoteAddress LocalSubnet" in command
    assert "Windows must treat that Wi-Fi as a Private network" in output[output.index(command) :]
    assert "tailscale serve --bg http://127.0.0.1:8765" in output
    assert "Ctrl+Alt+V  (default)" in output
    assert "ntfy_topic_url" in output
    assert machine.prompts() == [
        "Choose [Enter = default]",
        "Ask Windows for approval and add both rules now? [y/N]",
        "Add this folder to the PATH of your account? [Y/n]",
    ]
    assert_warned_before_start(output)

    config = tomllib.loads((machine.config_dir / "config.toml").read_text(encoding="utf-8"))
    assert re.fullmatch(r"[0-9a-f]{64}", config["token"])
    assert config["start_dictation_shortcut"] == "ctrl+alt+v"
    assert [key for key in config if "shortcut" in key] == ["start_dictation_shortcut"]
    assert config["token"] not in output
    paired = machine.identity()
    assert set(paired) == {"config.toml", "receiver-cert.pem", "receiver-key.pem"}
    assert (machine.model_cache / "hub").is_dir()

    # Nobody said yes, so the PATH is as it was. The printed line makes voice-qr work in new windows.
    assert machine.user_path() == path_before
    assert "Pair again  : & '" in output
    (line,) = (line for line in output.splitlines() if "SetValue('Path'" in line)
    assert powershell(line).returncode == 0
    path, kind = path_before
    assert machine.user_path() == (f"{path};{machine.app_dir / 'bin'}", kind)
    for shown in machine.voice_qr():
        assert f"Bearer token: {config['token']}" in shown
        assert "\u2588" in shown
        assert "is not running" not in shown
    assert machine.identity() == paired

    # The logon task: this user only, no administrator rights, no console.
    task = machine.task()
    assert task is not None
    assert task["State"] == "Running"
    assert Path(task["Execute"]) == machine.app_dir / "venv" / "Scripts" / "pythonw.exe"
    assert (task["LogonType"], task["RunLevel"], task["Trigger"]) == ("Interactive", "Limited", "MSFT_TaskLogonTrigger")
    assert task["TriggerUser"]
    assert (task["TimeLimit"], task["Battery"]) == ("PT0S", True)
    assert healthy()
    receiver = machine.listener(8765)
    program = Path(receiver["Path"])
    assert program.name == "pythonw.exe"
    assert program.is_relative_to(machine.app_dir / "python"), "not the private Python"
    assert (receiver["Window"], receiver["Consoles"]) == (0, 0)
    receiver_log = (machine.data_dir / "logs" / "receiver.log").read_text(encoding="utf-8")
    assert "listening on" in receiver_log
    assert "Start-Dictation shortcut ctrl+alt+v is not active: set `ntfy_topic_url`" in receiver_log

    # The task can be stopped and started again.
    powershell("Stop-ScheduledTask voice-for-terminal")
    assert wait_until(lambda: not healthy(), 20)
    powershell("Start-ScheduledTask voice-for-terminal")
    assert wait_until(healthy)

    # A re-run where the user says no. It replaces voice-qr, even when that is another version that still runs.
    voice_qr = machine.app_dir / "bin" / "voice-qr.exe"
    shutil.copyfile(os.environ["COMSPEC"], voice_qr)
    with subprocess.Popen([voice_qr, "/d"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as running:
        time.sleep(1)
        assert running.poll() is None
        output = machine.install(answer="n")
        assert running.poll() is not None
    assert machine.returncode == 0
    for shown in machine.voice_qr():
        assert f"Bearer token: {config['token']}" in shown
    assert "keeping the choice saved" in output
    assert "Pair again  : voice-qr" in output
    assert machine.prompts() == ["Ask Windows for approval and add both rules now? [y/N]"]
    assert machine.identity() == paired
    assert "The firewall was not changed" in output
    assert machine.elevation_count() == 0
    assert_warned_before_start(output)

    # An upgrade that cannot download leaves the running Receiver alone.
    receiver = machine.listener(8765)
    archive_url = machine.env["VOICE_FOR_TERMINAL_ARCHIVE_URL"]
    machine.env["VOICE_FOR_TERMINAL_ARCHIVE_URL"] = archive_url.replace("main.zip", "missing.zip")
    output = machine.install()
    assert machine.returncode != 0
    assert "404" in output
    assert machine.listener(8765)["Id"] == receiver["Id"]

    # One that fails after the Receiver stopped starts it again, and still fails.
    machine.env["VOICE_FOR_TERMINAL_ARCHIVE_URL"] = archive_url.replace("main.zip", "broken.zip")
    output = machine.install()
    machine.env["VOICE_FOR_TERMINAL_ARCHIVE_URL"] = archive_url
    assert machine.returncode != 0
    assert "Could not install the Receiver" in output
    assert "the installed Receiver is running again" in output
    assert "is ready" not in output and "\u2588" not in output
    assert healthy()
    assert machine.identity() == paired

    # One that is stopped at the firewall question, the way the console does for Ctrl+C, starts it again too.
    reached = machine.stubs.parent / "reached"
    script = (
        f"function Read-Host {{ $null = New-Item '{reached}'; Start-Sleep 60 }}; "
        f"Get-Content -Raw '{INSTALL_SCRIPT}' | Invoke-Expression"
    ).replace("'", "''")
    output = machine.install(
        f"$shell = [powershell]::Create(); $null = $shell.AddScript('{script}'); $run = $shell.BeginInvoke(); "
        "$until = (Get-Date).AddSeconds(300); while (-not $run.IsCompleted -and (Get-Date) -lt $until -and "
        f"-not (Test-Path '{reached}')) {{ Start-Sleep -Milliseconds 100 }}; "
        "$shell.Stop(); $shell.Streams.Information | ForEach-Object { Write-Host $_.MessageData }; "
        "Write-Host \"after [$env:UV_CACHE_DIR$env:PYTHONSAFEPATH$env:VFT_REMOVE_PATH]\""
    )
    assert reached.exists()
    assert output.count("The upgrade was interrupted, but the installed Receiver is running again.") == 1
    assert "The upgrade failed" not in output
    assert "after []" in output
    assert healthy()
    assert machine.identity() == paired
    receiver = machine.listener(8765)

    # A re-run where the user says yes but Windows approval is refused still succeeds. The TCP rule
    # alone is not enough: without the mDNS one the iPhone cannot find the Receiver.
    machine.query(
        "New-NetFirewallRule -DisplayName vft-tcp-only -Group voice-for-terminal -Direction Inbound -Action Allow "
        f"-Program '{program}' -Protocol TCP -LocalPort 8766 -Profile Private -RemoteAddress LocalSubnet | "
        "ForEach-Object { @{ Name = $_.Name } }"
    )
    output = machine.install(answer="y", approve=False)
    assert machine.returncode == 0
    assert "Keeping existing config" in output
    assert machine.elevation_count() == 1
    assert "The firewall rules were not added" in output and "New-NetFirewallRule" in output
    assert_warned_before_start(output)
    assert machine.identity() == paired
    assert machine.listener(8765)["Id"] != receiver["Id"]
    assert [rule["Protocol"] for rule in machine.firewall_rules() if rule["Action"] == "Allow"] == ["TCP"]

    # An approved re-run replaces the block rules Windows makes when a standard user clicks Allow.
    machine.query(
        "'TCP', 'UDP' | ForEach-Object { New-NetFirewallRule -DisplayName pythonw.exe -Direction Inbound "
        f"-Action Block -Program '{str(program).lower()}' -Protocol $_ }} | ForEach-Object {{ @{{ Name = $_.Name }} }}"
    )
    output = machine.install(answer="y")
    assert machine.returncode == 0
    assert "Added the two firewall rules" in output and "New-NetFirewallRule" not in output
    assert output.count("Windows must treat that Wi-Fi as a Private network") == 1
    assert machine.elevation_count() == 2, "both rules take one approval"
    rules = sorted(machine.firewall_rules(), key=lambda rule: rule["Protocol"])
    assert [Path(rule.pop("Program")) for rule in rules] == [program, program]
    scope = {"Action": "Allow", "Direction": "Inbound", "Profile": "Private", "RemoteAddress": "LocalSubnet"}
    assert rules == [
        {**scope, "Protocol": "TCP", "LocalPort": "8766"},
        {**scope, "Protocol": "UDP", "LocalPort": "5353"},
    ]

    # Another process that answers /health never passes for the Receiver.
    powershell("Stop-ScheduledTask voice-for-terminal")
    assert wait_until(lambda: not healthy(), 20)
    with serve(("127.0.0.1", 8765), StaleReceiver):
        output = machine.install()
        assert machine.returncode != 0
        assert "Port 8765 is already used by another program" in output
        assert "The Receiver is stopped. Running this installer again fixes it" in output
        assert "is running again" not in output
        # The same process, taking the port just after the installer found it free.
        hide_once = (
            "function Get-NetTCPConnection { if ($global:asked) { NetTCPIP\\Get-NetTCPConnection @args } "
            "else { $global:asked = $true } }; "
        )
        output = machine.install(f"{hide_once}& '{INSTALL_SCRIPT}'")
        assert machine.returncode != 0
        assert "The Receiver stopped before it was ready" in output
        assert "Scan it" not in output and "\u2588" not in output

    # When Windows refuses to remove the logon task, nothing is removed. Like the real command, this one
    # comes from a module, so it does not see the installer's error preference.
    refused = (
        "Import-Module ScheduledTasks; "
        "New-Module { function Unregister-ScheduledTask { [CmdletBinding()] param($TaskName, [switch]$Confirm) "
        "Write-Error 'Access is denied.' } } | Import-Module; "
    )
    for flags in ("-Uninstall", "-Uninstall -Purge"):
        output = machine.install(f"{refused}& '{INSTALL_SCRIPT}' {flags}")
        assert machine.returncode != 0
        # PowerShell wraps error messages at the console width.
        assert "Accessisdenied.RunthesamecommandfromthisaccountinPowerShellasadministrator." in "".join(output.split())
        assert "Removed the Receiver" not in output
        assert machine.task() is not None
        assert (machine.app_dir / "venv" / "Scripts" / "pythonw.exe").is_file()
        assert machine.identity() == paired
        assert machine.model_cache.is_dir()

    # Uninstall keeps what a reinstall needs.
    output = machine.install(f"& ([scriptblock]::Create((Get-Content -Raw '{INSTALL_SCRIPT}'))) -Uninstall")
    assert machine.returncode == 0
    assert machine.task() is None
    assert not machine.app_dir.exists()
    assert machine.user_path() == path_before
    assert machine.identity() == paired
    assert machine.model_cache.is_dir()
    assert "Kept the Receiver's Windows Firewall rules" in output
    assert len(machine.firewall_rules()) == 2
    assert machine.elevation_count() == 2

    # A computer that cannot list its firewall rules, for example with the firewall service disabled.
    unreadable = "function Get-NetFirewallApplicationFilter { throw 'The service cannot be started.' }; "
    output = machine.install(f"{unreadable}& '{INSTALL_SCRIPT}' -Uninstall")
    assert machine.returncode == 0
    assert "Could not read the Windows Firewall rules: The service cannot be started." in output
    assert "Kept the Receiver's Windows Firewall rules" not in output
    assert "Kept the speech models and logs" in output.splitlines()[-1]

    # A reinstall on a computer with an NVIDIA driver and Tailscale already in use. CI has no GPU,
    # so this also covers a GPU that turns out to be unusable.
    machine.stub("nvidia-smi", "exit /b 0")
    tailscale = FakeTailscale(machine.stubs, serve=root_route())
    output = machine.install()
    assert machine.returncode == 0
    assert "NVIDIA GPU found. The first install downloads about 2.9 GB" in output
    assert output.index("2.9 GB") < output.index("Downloading")
    assert re.search(r"engine=faster-whisper model=tiny\.en device=cpu compute_type=int8", output)
    assert machine.elevation_count() == 2, "the firewall rules are still there, so nothing to approve"
    assert f"Receiver over Tailscale (for use away from this Wi-Fi): {TAILSCALE_URL}" in output
    assert "Tailscale already routes to the Receiver" in output
    assert machine.identity() == paired
    installed = subprocess.run(
        [str(machine.app_dir / "venv" / "Scripts" / "python.exe"), "-c", CHECK_CUDA],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert installed.returncode == 0, installed.stderr
    assert json.loads(installed.stdout) == {
        "ctranslate2": "4.9.3",
        "nvidia-cublas-cu12": "12.9.2.10",
        "nvidia-cudnn-cu12": "9.10.2.21",
        "nvidia-cuda-nvrtc-cu12": "12.9.86",
    }

    # Purge removes everything the Receiver owns, its Tailscale route too, and nothing else.
    shared_cache = Path.home() / ".cache" / "huggingface" / "vft-owner-file"
    shared_cache.parent.mkdir(parents=True, exist_ok=True)
    shared_cache.write_text("owner", encoding="utf-8")
    machine.query(
        "New-NetFirewallRule -DisplayName vft-owner-rule -Direction Inbound -Action Allow -Protocol TCP "
        "-LocalPort 18766 -Program 'C:\\owner\\app.exe' | ForEach-Object { @{ Name = $_.Name } }"
    )
    # When the firewall rules cannot be read, purge does not claim that they are gone.
    output = machine.install(f"{unreadable}& '{INSTALL_SCRIPT}' -Uninstall -Purge")
    assert machine.returncode == 0
    assert machine.elevation_count() == 2
    assert "Could not read the Windows Firewall rules: The service cannot be started." in output
    assert "Remove-NetFirewallRule" in output
    assert "its firewall rules may be left." in output.splitlines()[-1]
    assert "Removed the Tailscale Serve route to this Receiver" in output
    assert tailscale.serve()["Web"] == {"laptop.example.ts.net:443": {"Handlers": {}}}
    assert not machine.data_dir.exists()
    assert not machine.config_dir.exists()

    # Without administrator approval the firewall rules stay, and the last line says so.
    output = machine.install(f"& '{INSTALL_SCRIPT}' -Uninstall -Purge", approve=False)
    assert machine.returncode == 0
    assert machine.elevation_count() == 3
    assert "The Receiver's firewall rules are still there" in output
    assert "Remove-NetFirewallRule" in output
    assert "everything it owned except those firewall rules." in output.splitlines()[-1]
    assert sorted(rule["Protocol"] for rule in machine.firewall_rules()) == ["TCP", "UDP"]

    output = machine.install(f"& '{INSTALL_SCRIPT}' -Uninstall -Purge")
    assert machine.returncode == 0
    assert machine.elevation_count() == 4
    assert "everything it owned." in output.splitlines()[-1]
    assert machine.task() is None
    assert not machine.data_dir.exists()
    assert not machine.config_dir.exists()
    assert machine.firewall_rules() == []
    assert machine.query("Get-NetFirewallRule -DisplayName vft-owner-rule | ForEach-Object { @{ Name = $_.Name } }")
    assert shared_cache.read_text(encoding="utf-8") == "owner"
    assert set(tailscale.calls()) == {"status --json", "serve status --json", REMOVE_ROUTE}
    assert tailscale.calls().count(REMOVE_ROUTE) == 1

    # With no firewall rules left, a plain uninstall does not claim to keep any.
    output = machine.install(f"& '{INSTALL_SCRIPT}' -Uninstall")
    assert machine.returncode == 0
    assert "Windows Firewall rules" not in output


@windows_only
@pytest.mark.skipif("VFT_WINDOWS_INSTALL_E2E" not in os.environ, reason="changes the real user profile")
def test_a_real_logon_task_of_another_account_is_left_alone(machine: Machine) -> None:
    owner = "Get-ScheduledTask voice-for-terminal | ForEach-Object { @{ State = \"$($_.State)\"; User = $_.Principal.UserId } }"
    machine.query(
        "Register-ScheduledTask -TaskName voice-for-terminal -Action (New-ScheduledTaskAction -Execute cmd.exe) "
        "-Principal (New-ScheduledTaskPrincipal -UserId S-1-5-19 -LogonType ServiceAccount) | "
        "ForEach-Object { @{ Name = $_.TaskName } }"
    )
    try:
        before = machine.query(owner)
        for flags in ("", "-Uninstall", "-Uninstall -Purge"):
            output = machine.install(f"& '{INSTALL_SCRIPT}' {flags}")
            assert machine.returncode != 0
            # PowerShell wraps error messages at the console width.
            assert "belongstoanotheraccount" in "".join(output.split())
            assert "Downloading" not in output and "Removed" not in output
            assert machine.query(owner) == before
            assert not machine.app_dir.exists()
    finally:
        powershell("Unregister-ScheduledTask -TaskName voice-for-terminal -Confirm:$false")


# CTranslate2 finds cuBLAS and cuDNN by these file names, so look them up the same way it does.
CHECK_CUDA = """
import ctypes, json
from importlib.metadata import version
from voice_for_terminal.transcribe import _preload_nvidia_libs
_preload_nvidia_libs()
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
kernel32.LoadLibraryA.restype = ctypes.c_void_p
for name in (b'cublas64_12.dll', b'cublasLt64_12.dll', b'cudnn_ops64_9.dll'):
    assert kernel32.LoadLibraryA(name), (name, ctypes.get_last_error())
names = ('ctranslate2', 'nvidia-cublas-cu12', 'nvidia-cudnn-cu12', 'nvidia-cuda-nvrtc-cu12')
print(json.dumps({name: version(name) for name in names}))
"""
