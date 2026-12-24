"""install.sh on macOS, and --uninstall / --purge on macOS and Linux, in an isolated HOME.

Every system command is a stub on an isolated PATH, so these run on Linux and macOS CI
runners alike. The macOS stubs fake `uname`, `sw_vers` and `launchctl`; the real macOS
bash 3.2 runs the script when the runner provides it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import pty
import select
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import termios
import time

import pytest

from test_install_script import (
    INSTALL_SCRIPT,
    REPO_ROOT,
    SPEED_ESTIMATE,
    InstallerHarness,
    _drop_receiver_dependency,
    _keep_receiver_dependency_unavailable,
    _project_folder,
    _script_that_waits_one_second_for_tailscale,
    _write_exec,
)
from voice_for_terminal import tls
from voice_for_terminal.config import load_config


LABEL = "voice-for-terminal"
UID = os.getuid()
DOMAIN = f"gui/{UID}"
# macOS ships bash 3.2; use it when it exists so bash 4+ only syntax cannot slip in.
BASH = "/bin/bash" if sys.platform == "darwin" else shutil.which("bash")
MAC_TOOLS = ("tar", "gzip","head", "sed", "grep", "mktemp", "sleep", "date", "id", "tee")


class MacHarness(InstallerHarness):
    """A Mac with no git, no Python, no uv and no Xcode tools, running macOS `macos_version`."""

    def __init__(self, tmp_path: Path, *, macos_version: str = "14.5", machine: str = "arm64") -> None:
        # The base constructor already calls set_curl, which serves this tarball.
        self.archive = tmp_path / "source.tar.gz"
        super().__init__(tmp_path)
        for name in (
            "git",
            "python3",
            "systemctl",
            "sudo",
            "nvidia-smi",
            "omarchy-clipboard-paste-text",
            "wl-copy",
            "wtype",
        ):
            self.remove_bin(name)
        for name in MAC_TOOLS:
            real = shutil.which(name)
            if real and not (self.bin_dir / name).exists():
                (self.bin_dir / name).symlink_to(real)
        self.set_uv(enabled=False)
        self.make_archive()
        self.loaded_flag = self.state_dir / "agent-loaded"
        self.bootstrap_fail_flag = self.state_dir / "bootstrap-fails"
        self.set_uname(machine)
        self.set_sw_vers(macos_version)
        self.set_launchctl()
        self.set_curl(ok_after=1)
        self.set_tailscale()

    @property
    def install_dir(self) -> Path:
        return self.home / ".local" / "share" / "voice-for-terminal"

    @property
    def config_dir(self) -> Path:
        return self.home / ".config" / "voice-for-terminal"

    @property
    def plist(self) -> Path:
        return self.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"

    def make_archive(self, version: str = "1", extra: str | None = None) -> None:
        """Pack the files install.sh needs into a GitHub-style source tarball."""
        staging = self.tmp_path / "archive-src" / "voice-for-terminal-main"
        shutil.rmtree(staging.parent, ignore_errors=True)
        (staging / "laptop" / "systemd").mkdir(parents=True)
        for name in ("config.example.toml", "pyproject.toml"):
            shutil.copy2(REPO_ROOT / "laptop" / name, staging / "laptop" / name)
        (staging / "VERSION").write_text(f"{version}\n", encoding="utf-8")
        if extra is not None:
            (staging / extra).write_text("new\n", encoding="utf-8")
        (staging / ".hidden-file").write_text("x\n", encoding="utf-8")
        with tarfile.open(self.archive, "w:gz") as tar:
            tar.add(staging, arcname="voice-for-terminal-main")

    def set_uname(self, machine: str) -> None:
        self.remove_bin("uname")
        _write_exec(
            self.bin_dir / "uname",
            f'#!/usr/bin/env bash\ncase "${{1:-}}" in -m) echo {machine};; *) echo Darwin;; esac\n',
        )

    def set_sw_vers(self, version: str) -> None:
        self.remove_bin("sw_vers")
        _write_exec(
            self.bin_dir / "sw_vers",
            f'#!/usr/bin/env bash\n[[ "${{1:-}}" == "-productVersion" ]] && echo {version}\n',
        )

    def set_launchctl(
        self,
        *,
        gui_session: bool = True,
        agent: str = "running",
        pid: int = 4242,
        unload_checks: int = 0,
    ) -> None:
        """Stub launchctl. After `bootout` the job stays loaded, and its Receiver answering,
        for `unload_checks` more `launchctl print` calls (-1: it never unloads). `agent` is what `launchctl print` shows once the job is loaded:
        running, crashed (restart loop after exit code 1) or stopped (exited cleanly)."""
        self.remove_bin("launchctl")
        unloading = self.state_dir / "agent-unloading"
        state, last_exit = {
            "running": ("running", "(never exited)"),
            "crashed": ("spawn scheduled", "1"),
            "stopped": ("not running", "0"),
        }[agent]
        pid_line = f"\\tpid = {pid}\\n" if agent == "running" else ""
        _write_exec(
            self.bin_dir / "launchctl",
            f"""#!/usr/bin/env bash
echo "launchctl $*" >> "{self.log_file}"
case "${{1:-}}" in
  print)
    if [[ "${{2:-}}" == "{DOMAIN}" ]]; then
      [[ "{gui_session}" == True ]] && exit 0
      exit 113
    fi
    [[ -f "{self.loaded_flag}" ]] || exit 113
    if [[ -f "{unloading}" ]]; then
      left="$(cat "{unloading}")"
      if [[ "$left" -eq 0 ]]; then
        rm -f "{self.loaded_flag}" "{self.service_started_flag}" "{unloading}"
        exit 113
      fi
      echo "$((left - 1))" > "{unloading}"
    fi
    printf '{DOMAIN}/{LABEL} = {{\\n\\tstate = {state}\\n{pid_line}\\tlast exit code = {last_exit}\\n}}\\n'
    ;;
  bootout)
    [[ -f "{self.loaded_flag}" ]] || exit 113
    echo "{unload_checks}" > "{unloading}"
    ;;
  bootstrap)
    if [[ -f "{self.bootstrap_fail_flag}" ]]; then
      echo "Bootstrap failed: 5: Input/output error" >&2
      exit 5
    fi
    [[ -f "${{3:-}}" ]] || exit 1
    touch "{self.loaded_flag}" "{self.service_started_flag}"
    ;;
esac
exit 0
""",
        )

    def set_uv(self, *, enabled: bool) -> None:
        """Without `enabled`, uv is not on PATH; `uv-base` is what the uv installer drops.

        The uv on PATH is an old one that, like uv 0.5.0, has no --managed-python flag.
        """
        super().set_uv(enabled=True)
        base = self.bin_dir / "uv-base"
        (self.bin_dir / "uv").replace(base)
        if enabled:
            _write_exec(
                self.bin_dir / "uv",
                f"""#!/usr/bin/env bash
echo "uv-env UV_PYTHON_INSTALL_DIR=${{UV_PYTHON_INSTALL_DIR:-}} UV_CACHE_DIR=${{UV_CACHE_DIR:-}}" >> "{self.log_file}"
if [[ "$1" == venv ]]; then
  echo "uv-venv-preference ${{UV_PYTHON_PREFERENCE:-}}" >> "{self.log_file}"
  if [[ " $* " == *" --managed-python "* ]]; then
    echo "error: unexpected argument '--managed-python' found" >&2
    exit 2
  fi
fi
exec "{base}" "$@"
""",
            )

    def set_curl(self, *, ok_after: int = 1, use_real: bool = False, stale_receiver: bool = False) -> None:
        """Serve the source tarball and the uv installer; everything else is the /health stub."""
        super().set_curl(ok_after=ok_after, use_real=use_real, stale_receiver=stale_receiver)
        base = self.bin_dir / "curl-base"
        (self.bin_dir / "curl").replace(base)
        uv_installer = self.state_dir / "uv-installer.sh"
        uv_installer.write_text(
            f'mkdir -p "$UV_UNMANAGED_INSTALL"\ncp "{self.bin_dir / "uv-base"}" "$UV_UNMANAGED_INSTALL/uv"\n'
            f'echo "uv-installed UV_UNMANAGED_INSTALL=$UV_UNMANAGED_INSTALL" >> "{self.log_file}"\n',
            encoding="utf-8",
        )
        _write_exec(
            self.bin_dir / "curl",
            f"""#!/usr/bin/env bash
case "$*" in
  *astral.sh/uv/*)
    echo "curl $*" >> "{self.log_file}"
    cat "{uv_installer}"
    exit 0
    ;;
  *.tar.gz*)
    echo "curl $*" >> "{self.log_file}"
    out=""
    prev=""
    for arg in "$@"; do
      [[ "$prev" == "-o" ]] && out="$arg"
      prev="$arg"
    done
    cp "{self.archive}" "$out"
    exit 0
    ;;
esac
exec "{base}" "$@"
""",
        )

    def env(self, extra_env: dict[str, str] | None = None) -> dict[str, str]:
        env = super().env(extra_env)
        for key in ("WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "VOICE_FOR_TERMINAL_REPO_URL"):
            env.pop(key, None)
        env["VOICE_FOR_TERMINAL_ARCHIVE_URL"] = "https://example.invalid/voice-for-terminal/main.tar.gz"
        return env

    def run_script(self, *args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self.bin_dir / "bash"), str(INSTALL_SCRIPT), *args],
            text=True,
            capture_output=True,
            env=self.env(extra_env),
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            timeout=60,
            # A test run started in the background ignores Ctrl+C, and its children would too.
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )

    def run(self, *, piped: bool = False, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return self.run_script(extra_env=extra_env)


def _mac(tmp_path: Path, **kwargs: object) -> MacHarness:
    h = MacHarness(tmp_path, **kwargs)  # type: ignore[arg-type]
    if BASH:
        h.remove_bin("bash")
        (h.bin_dir / "bash").symlink_to(BASH)
    return h


def _index(calls: list[str], prefix: str) -> int:
    return next(i for i, call in enumerate(calls) if call.startswith(prefix))


def test_fresh_macos_install_provisions_private_python_service_and_pairing(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    h.set_curl(ok_after=3)

    res = h.run()
    assert res.returncode == 0, res.stderr

    venv = h.install_dir / ".venv"
    venv_python = venv / "bin" / "python"
    calls = h.calls()
    # No git, no system Python and no uv are on this Mac's PATH.
    assert not (h.install_dir / ".git").exists()
    assert (h.install_dir / "VERSION").read_text(encoding="utf-8") == "1\n"
    assert (h.install_dir / ".hidden-file").is_file()
    assert any(c.startswith("uv-installed UV_UNMANAGED_INSTALL=") for c in calls)
    assert any(c.startswith("curl -LsSf https://astral.sh/uv/0.12.22/install.sh") for c in calls)
    assert f"uv venv --python 3.12 {venv}" in calls
    assert f"uv pip install --python {venv_python} --only-binary :all: -e {h.install_dir / 'laptop'}" in calls
    uv_env = [c for c in calls if c.startswith("uv-env ")]
    assert uv_env == [] or all(
        f"UV_PYTHON_INSTALL_DIR={h.install_dir / 'runtime' / 'python'}" in c for c in uv_env
    )

    config_file = h.config_dir / "config.toml"
    assert stat.S_IMODE(config_file.stat().st_mode) == 0o600
    cfg = load_config(config_file)
    cfg.validate_for_server()
    assert len(cfg.token) == 64
    assert tls.load_identity(h.tls_dir) is not None

    plist = plistlib.loads(h.plist.read_bytes())
    assert plist["Label"] == LABEL
    assert plist["ProgramArguments"] == [str(venv_python), "-m", "voice_for_terminal.server", "--config", str(config_file)]
    assert plist["RunAtLoad"] is True
    assert plist["KeepAlive"] == {"SuccessfulExit": False}
    hf_home = str(h.home / "Library" / "Caches" / "voice-for-terminal" / "huggingface")
    assert plist["EnvironmentVariables"]["HF_HOME"] == hf_home
    assert plist["EnvironmentVariables"]["HF_HUB_CACHE"] == f"{hf_home}/hub"
    log_file = str(h.home / "Library" / "Logs" / "voice-for-terminal" / "receiver.log")
    assert plist["StandardOutPath"] == plist["StandardErrorPath"] == log_file

    # The LaunchAgent is replaced (stopped, then loaded), never a bare systemd-style restart.
    assert _index(calls, f"launchctl bootout {DOMAIN}/{LABEL}") < _index(calls, f"launchctl bootstrap {DOMAIN} {h.plist}")
    assert not any(c.startswith("systemctl") for c in calls)
    assert "tailscale serve --bg http://127.0.0.1:8765" in calls

    output = res.stdout + res.stderr
    assert "macOS may ask whether python3 or python3.12 may accept incoming network connections" in output
    assert "Choose Allow" in output
    assert "Pasting needs Accessibility" in output
    assert "System Settings > Privacy & Security > Accessibility" in output
    assert "This is /voice for terminal: a private copy of Python that only it uses. Choose Allow" in output
    assert "macOS calls it python3 or python3.12. This is /voice for terminal: a private copy that only it uses. Switch it on once." in output
    assert "about 1.6 GB" in output
    assert SPEED_ESTIMATE in res.stdout
    assert any(ch in res.stdout for ch in ("▀", "▄", "█"))
    assert res.stdout.index(SPEED_ESTIMATE) < res.stdout.index("Receiver on this Wi-Fi:")
    assert cfg.token not in output
    assert "Tailscale is set up too" in res.stdout
    # The summary documents both uninstall flags.
    assert "install.sh --uninstall " in res.stdout
    assert "install.sh --uninstall --purge" in res.stdout
    assert f"tail -f {log_file}" in res.stdout


def test_macos_install_piped_from_curl_reads_no_input_from_the_script(tmp_path: Path) -> None:
    h = _mac(tmp_path)

    res = subprocess.run(
        [str(h.bin_dir / "bash")],
        input=INSTALL_SCRIPT.read_text(encoding="utf-8"),
        text=True,
        capture_output=True,
        env=h.env(),
        start_new_session=True,
        timeout=60,
    )

    assert res.returncode == 0, res.stderr
    assert "/voice for terminal laptop receiver is ready." in res.stdout


def test_macos_uses_an_installed_uv_and_the_smaller_download_off_apple_silicon(tmp_path: Path) -> None:
    h = _mac(tmp_path, machine="x86_64")
    h.set_uv(enabled=True)

    res = h.run()
    assert res.returncode == 0, res.stderr

    calls = h.calls()
    assert not any(c.startswith("uv-installed") for c in calls)
    assert "uv-venv-preference only-managed" in calls
    assert f"uv venv --python 3.12 {h.install_dir / '.venv'}" in calls
    assert any(
        c == f"uv-env UV_PYTHON_INSTALL_DIR={h.install_dir / 'runtime' / 'python'} "
        f"UV_CACHE_DIR={h.install_dir / 'runtime' / 'cache'}"
        for c in calls
    )
    assert "about 0.5 GB" in res.stdout + res.stderr


@pytest.mark.parametrize("version", ["12.7.6", "11.7", "10.15.7"])
def test_macos_older_than_13_is_refused_with_nothing_installed(tmp_path: Path, version: str) -> None:
    h = _mac(tmp_path, macos_version=version)

    res = h.run()

    assert res.returncode != 0
    assert f"macOS 13 (Ventura) or newer is required (detected: macOS {version})" in res.stderr
    assert not h.install_dir.exists()
    assert not h.config_dir.exists()
    assert not h.plist.exists()
    assert not any(c.startswith(("uv", "curl", "launchctl bootstrap")) for c in h.calls())


@pytest.mark.parametrize(("version", "asks"), [("14.5", False), ("15.0", True), ("26.1", True)])
def test_macos_15_and_newer_explain_the_local_network_question(tmp_path: Path, version: str, asks: bool) -> None:
    h = _mac(tmp_path, macos_version=version)

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert ("Privacy & Security > Local Network" in res.stdout) is asks


@pytest.mark.parametrize("has_tools", [False, True])
def test_macos_without_developer_tools_explains_the_window_that_offers_them(tmp_path: Path, has_tools: bool) -> None:
    h = _mac(tmp_path)
    _write_exec(h.bin_dir / "xcode-select", f"#!/usr/bin/env bash\nexit {0 if has_tools else 2}\n")

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert ("If macOS offers to install developer tools" in res.stdout) is not has_tools


def test_macos_13_is_accepted(tmp_path: Path) -> None:
    h = _mac(tmp_path, macos_version="13.7", machine="x86_64")

    res = h.run()

    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("machine", ["x86_64", "arm64"])
def test_macos_install_and_upgrade_never_build_packages_from_source(tmp_path: Path, machine: str) -> None:
    h = _mac(tmp_path, macos_version="13.7", machine=machine)

    for _ in ("install", "upgrade"):
        res = h.run()
        assert res.returncode == 0, res.stderr
        installs = [c for c in h.calls() if c.startswith("uv pip ")]
        assert len(installs) == 1
        assert " --only-binary :all: " in installs[0]
        h.log_file.unlink()


def test_macos_without_a_complete_set_of_ready_made_packages_stops_with_one_clear_line(tmp_path: Path) -> None:
    h = _mac(tmp_path, macos_version="13.7", machine="x86_64")
    h.set_uv(enabled=True)
    _write_exec(
        h.bin_dir / "uv",
        f"""#!/usr/bin/env bash
if [[ "$1" == pip ]]; then
  echo "error: No solution found when resolving dependencies" >&2
  exit 1
fi
exec "{h.bin_dir / 'uv-base'}" "$@"
""",
    )

    res = h.run()

    assert res.returncode != 0
    errors = [line for line in res.stderr.splitlines() if "ERROR:" in line]
    assert len(errors) == 1
    assert "some package has no ready-made version for this Mac" in errors[0]
    assert not h.config_dir.exists()
    assert not h.plist.exists()


def test_macos_without_a_desktop_session_is_refused(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    h.set_launchctl(gui_session=False)

    res = h.run()

    assert res.returncode != 0
    assert "No graphical login session found" in res.stderr
    assert not h.install_dir.exists()


def test_rerun_upgrades_in_place_and_keeps_config_token_certificate_and_runtime(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    first = h.run()
    assert first.returncode == 0, first.stderr

    config_file = h.config_dir / "config.toml"
    config_before = config_file.read_text(encoding="utf-8")
    identity = tls.load_identity(h.tls_dir)
    marker = h.install_dir / "runtime" / "accessibility-runtime"
    runtime_before = marker.read_text(encoding="utf-8")
    venv_python = h.install_dir / ".venv" / "bin" / "python"
    venv_python_before = venv_python.read_text(encoding="utf-8")
    (h.install_dir / "stale-file-from-old-release").write_text("x", encoding="utf-8")
    h.make_archive(version="2")
    h.log_file.unlink()

    second = h.run()

    assert second.returncode == 0, second.stderr
    assert (h.install_dir / "VERSION").read_text(encoding="utf-8") == "2\n"
    assert not (h.install_dir / "stale-file-from-old-release").exists()
    assert config_file.read_text(encoding="utf-8") == config_before
    assert tls.load_identity(h.tls_dir) == identity
    # The private Python and virtualenv are kept, so the path macOS trusts does not change.
    assert not any(c.startswith("uv venv") for c in h.calls())
    assert venv_python.read_text(encoding="utf-8") == venv_python_before
    assert "Keeping the private Python 3.12 runtime" in second.stdout
    assert marker.read_text(encoding="utf-8") == runtime_before
    assert "Pasting needs Accessibility" not in second.stdout + second.stderr
    assert "your earlier choice still applies" in second.stdout
    # The LaunchAgent is replaced again and the new one is what answers.
    calls = h.calls()
    assert _index(calls, f"launchctl bootout {DOMAIN}/{LABEL}") < _index(calls, f"launchctl bootstrap {DOMAIN} {h.plist}")
    assert "Receiver is healthy" in second.stdout
    assert not any(c.startswith("tailscale serve --bg") for c in calls)
    assert cfg_token(config_file) not in second.stdout + second.stderr


def _no_sleep(h: InstallerHarness) -> None:
    h.remove_bin("sleep")
    _write_exec(h.bin_dir / "sleep", "#!/usr/bin/env bash\nexit 0\n")


def test_upgrade_waits_for_launchd_to_finish_unloading_the_old_receiver(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    assert h.run().returncode == 0
    h.set_launchctl(unload_checks=2)
    _no_sleep(h)

    res = h.run()

    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("args", [(), ("--uninstall",)], ids=["install", "uninstall"])
@pytest.mark.parametrize("content", [".git/HEAD", "precious.txt"])
def test_macos_never_deletes_a_checkout_or_unrelated_files_at_the_install_path(
    tmp_path: Path, args: tuple[str, ...], content: str
) -> None:
    h = _mac(tmp_path)
    kept = h.install_dir / content
    kept.parent.mkdir(parents=True)
    kept.write_text("mine", encoding="utf-8")
    if content == ".git/HEAD":
        (h.install_dir / "laptop").mkdir()
        (h.install_dir / "laptop" / "pyproject.toml").write_text("local edit", encoding="utf-8")
    before = sorted(h.install_dir.rglob("*"))

    res = h.run_script(*args)

    assert res.returncode != 0
    assert "nothing was removed" in res.stderr
    assert sorted(h.install_dir.rglob("*")) == before
    assert kept.read_text(encoding="utf-8") == "mine"


def test_macos_speed_retry_command_uses_the_receivers_model_cache(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    (h.state_dir / "speed-fails").touch()

    res = h.run()

    assert res.returncode == 0, res.stderr
    hf_home = h.home / "Library" / "Caches" / "voice-for-terminal" / "huggingface"
    speed_bin = h.install_dir / ".venv" / "bin" / "voice-for-terminal-speed"
    assert f'Try again later with: HF_HOME="{hf_home}" HF_HUB_CACHE="{hf_home}/hub" {speed_bin}\n' in res.stderr


def cfg_token(config_file: Path) -> str:
    return load_config(config_file).token


def test_changed_runtime_guides_a_fresh_accessibility_grant(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    assert h.run().returncode == 0
    marker = h.install_dir / "runtime" / "accessibility-runtime"
    new_target = marker.read_text(encoding="utf-8").strip()
    marker.write_text("/old/runtime/python3.12\n", encoding="utf-8")

    res = h.run()

    assert res.returncode == 0, res.stderr
    output = res.stdout + res.stderr
    assert "The Receiver's private Python changed (it was /old/runtime/python3.12)" in output
    assert f"  {new_target}" in output
    assert marker.read_text(encoding="utf-8").strip() == new_target


def test_reinstall_after_uninstall_asks_for_accessibility_again(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    assert h.run().returncode == 0
    assert _uninstall(h).returncode == 0

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert "Pasting needs Accessibility" in res.stdout
    assert "your earlier choice still applies" not in res.stdout


def test_installer_waits_for_the_restarted_launch_agent_not_a_stale_receiver(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    h.set_launchctl(agent="crashed")
    # A stale Receiver answers /health although the new LaunchAgent crashes.
    h.set_curl(stale_receiver=True, ok_after=2)

    res = h.run()

    assert res.returncode != 0
    assert "exited (last exit code 1) before becoming healthy" in res.stderr
    assert "stale Receiver may still be holding the port" in res.stderr
    assert "is ready" not in res.stdout


def test_installer_fails_when_the_launch_agent_stops_while_health_answers(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    h.set_launchctl(agent="stopped")

    res = h.run()

    assert res.returncode != 0
    assert "last exit code 0" in res.stderr
    assert "is ready" not in res.stdout


def test_installer_refuses_to_start_next_to_a_stale_receiver(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    h.set_curl(stale_receiver=True)

    res = h.run()

    assert res.returncode != 0
    assert "A stale Receiver still answers at http://127.0.0.1:8765/health" in res.stderr
    assert not any(c.startswith(f"launchctl bootstrap") for c in h.calls())


def test_installer_rejects_health_from_another_process_on_the_port(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    _write_exec(h.bin_dir / "lsof", "#!/usr/bin/env bash\necho 999\n")

    res = h.run()

    assert res.returncode != 0
    assert "Something other than the new voice-for-terminal LaunchAgent (pid 4242) is listening on port 8765" in res.stderr


def test_installer_accepts_health_when_the_launch_agent_owns_the_port(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    _write_exec(h.bin_dir / "lsof", "#!/usr/bin/env bash\necho 4242\n")

    res = h.run()

    assert res.returncode == 0, res.stderr


def test_launch_agent_that_cannot_be_loaded_is_an_error(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    h.bootstrap_fail_flag.touch()

    res = h.run(extra_env={"PATH": str(h.bin_dir)})

    assert res.returncode != 0
    assert "launchctl could not load" in res.stderr


def test_health_timeout_names_the_log_and_the_pairing_command(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    h.set_curl(ok_after=0)

    res = h.run(extra_env={"VOICE_FOR_TERMINAL_HEALTH_TIMEOUT": "1", "VOICE_FOR_TERMINAL_HEALTH_INTERVAL": "1"})

    assert res.returncode != 0
    assert "Timed out after 1s" in res.stderr
    assert "tail -f " in res.stderr
    pair_bin = h.install_dir / ".venv" / "bin" / "voice-for-terminal-pair"
    assert f"pair your iPhone with: {pair_bin}" in res.stderr
    assert pair_bin.is_file()


@pytest.mark.parametrize("ending", ["fail", "interrupt"])
def test_macos_update_that_stops_before_its_packages_are_in_puts_the_old_version_back(
    tmp_path: Path, ending: str
) -> None:
    h = _mac(tmp_path)
    assert h.run().returncode == 0
    (h.install_dir / "laptop" / "old_module.py").write_text("old\n", encoding="utf-8")
    h.make_archive(version="2", extra="new_module.py")
    before = _source_tree(h)
    (h.install_dir / ".venv" / "old-package").touch()
    h.package_step.write_text(ending, encoding="utf-8")
    h.log_file.unlink()

    res = h.run()

    assert res.returncode != 0
    assert _source_tree(h) == before
    assert not (h.install_dir / ".previous-version").exists()
    assert "The update did not finish, so the version from before was put back." in res.stderr
    assert not any(c.startswith("launchctl bootout") for c in h.calls())
    assert (h.install_dir / ".venv" / "old-package").exists()

    h.package_step.unlink()
    again = h.run()
    assert again.returncode == 0, again.stderr
    assert (h.install_dir / "VERSION").read_text(encoding="utf-8") == "2\n"
    assert (h.install_dir / "new_module.py").is_file()
    assert not (h.install_dir / "laptop" / "old_module.py").exists()
    assert not (h.install_dir / ".previous-version").exists()


@pytest.mark.parametrize("move", range(1, 9))
def test_macos_update_interrupted_while_it_swaps_the_source_puts_the_old_version_back(
    tmp_path: Path, move: int
) -> None:
    h = _mac(tmp_path)
    assert h.run().returncode == 0
    h.make_archive(version="2", extra="new_module.py")
    before = _source_tree(h)
    count = h.state_dir / "moves"
    count.write_text("0", encoding="utf-8")
    real_mv = shutil.which("mv")
    h.remove_bin("mv")
    # Ctrl+C right after the given move: three old entries go out, then four new ones come in.
    _write_exec(
        h.bin_dir / "mv",
        f"""#!/usr/bin/env bash
"{real_mv}" "$@" || exit
n=$(( $(cat "{count}") + 1 ))
echo "$n" > "{count}"
if [[ "$n" -eq {move} ]]; then
  kill -INT 0
  sleep 5
fi
""",
    )

    res = h.run()

    if move < 8:
        assert res.returncode != 0
        assert _source_tree(h) == before
        assert "was put back" in res.stderr
    assert (h.install_dir / ".venv" / "bin" / "python").is_file()
    assert not (h.install_dir / ".previous-version").exists()


@pytest.mark.parametrize("failure", ["packages", "download", "extraction"])
def test_macos_pending_update_recovers_before_installation(tmp_path: Path, failure: str) -> None:
    h = _mac(tmp_path)
    assert h.run().returncode == 0
    before = _source_tree(h)
    (h.install_dir / ".venv" / "old-package").touch()
    h.make_archive(version="2", extra="new_module.py")
    h.package_step.write_text("kill", encoding="utf-8")
    assert h.run().returncode != 0
    if failure == "packages":
        h.package_step.write_text("fail", encoding="utf-8")
    elif failure == "download":
        h.package_step.unlink()
        _write_exec(h.bin_dir / "curl", "#!/usr/bin/env bash\nexit 22\n")
    else:
        h.package_step.unlink()
        h.archive.write_text("not an archive\n", encoding="utf-8")

    res = h.run()

    assert res.returncode != 0
    assert _source_tree(h) == before
    assert (h.install_dir / ".venv" / "old-package").exists()
    assert not (h.install_dir / ".previous-version").exists()


@pytest.mark.parametrize("available", [True, False])
def test_macos_receiver_dependencies_are_usable_after_environment_repair(tmp_path: Path, available: bool) -> None:
    h = _mac(tmp_path)
    assert h.run().returncode == 0
    _drop_receiver_dependency(h)
    runtime = h.install_dir / "runtime" / "python"
    runtime.mkdir(exist_ok=True)
    marker = runtime / "interpreter"
    marker.write_text("private runtime\n", encoding="utf-8")
    if not available:
        _keep_receiver_dependency_unavailable(h)
    h.make_archive(version="2")
    before = _source_tree(h)
    h.log_file.unlink()

    res = h.run()

    assert (res.returncode == 0) is available, res.stderr
    assert (h.install_dir / ".venv" / "old-environment").exists() is (not available)
    assert marker.read_text(encoding="utf-8") == "private runtime\n"
    assert not (h.install_dir / ".venv" / ".venv").exists()
    assert not (h.install_dir / ".previous-version").exists()
    assert len([c for c in h.calls() if c.startswith("uv venv ")]) == 1
    if available:
        assert (h.install_dir / "VERSION").read_text(encoding="utf-8") == "2\n"
        python = h.install_dir / ".venv" / "bin" / "python"
        assert subprocess.run([str(python), "-c", "import voice_for_terminal.server"], capture_output=True).returncode == 0
    else:
        assert _source_tree(h) == before
        assert "could not be loaded in the new Python environment" in res.stderr
        assert not any(c.startswith("launchctl bootout ") for c in h.calls())


@pytest.mark.parametrize(("ending", "creations"), [("fail-old", 1), ("fail", 1), ("caught-interrupt", 0)])
def test_macos_failed_package_install_makes_the_environment_anew_once(
    tmp_path: Path, ending: str, creations: int
) -> None:
    h = _mac(tmp_path)
    assert h.run().returncode == 0
    (h.install_dir / ".venv" / "old-environment").touch()
    h.make_archive(version="2")
    h.package_step.write_text(ending, encoding="utf-8")
    h.log_file.unlink()

    res = h.run()

    repaired = ending == "fail-old"
    assert (res.returncode == 0) is repaired, res.stderr
    assert (h.install_dir / ".venv" / "old-environment").exists() is (not repaired)
    assert (h.install_dir / "VERSION").read_text(encoding="utf-8") == ("2\n" if repaired else "1\n")
    assert not (h.install_dir / ".previous-version").exists()
    assert len([c for c in h.calls() if c.startswith("uv venv ")]) == creations
    assert ("some package has no ready-made version for this Mac" in res.stderr) is (ending == "fail")


def test_macos_first_install_checks_dependencies_once(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    _keep_receiver_dependency_unavailable(h)

    res = h.run()

    assert res.returncode != 0
    assert "could not be loaded in the new Python environment" in res.stderr
    assert "was put back" not in res.stderr
    assert len([c for c in h.calls() if c.startswith("uv venv ")]) == 1


def test_macos_second_interrupt_does_not_stop_putting_the_old_version_back(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    assert h.run().returncode == 0
    before = _source_tree(h)
    h.make_archive(version="2", extra="new_module.py")
    h.package_step.write_text("interrupt", encoding="utf-8")
    real_rm = shutil.which("rm")
    h.remove_bin("rm")
    _write_exec(
        h.bin_dir / "rm",
        f'''#!/usr/bin/env bash
if [[ "$*" == *voice-for-terminal-src.* ]]; then
  kill -INT 0
  sleep 1
fi
exec "{real_rm}" "$@"
''',
    )

    res = h.run()

    assert res.returncode != 0
    assert _source_tree(h) == before


def _source_tree(h: MacHarness) -> dict[str, str]:
    return {
        str(path.relative_to(h.install_dir)): path.read_text(encoding="utf-8")
        for path in sorted(h.install_dir.rglob("*"))
        if path.is_file() and path.relative_to(h.install_dir).parts[0] not in {".venv", "runtime"}
    }


@pytest.mark.parametrize("ending", ["KILL", "HUP"])
@pytest.mark.parametrize("move", [1, 2, 3])
def test_macos_first_install_that_stopped_while_it_moved_the_source_can_be_run_again(
    tmp_path: Path, move: int, ending: str
) -> None:
    h = _mac(tmp_path)
    count = h.state_dir / "moves"
    count.write_text("0", encoding="utf-8")
    real_mv = shutil.which("mv")
    h.remove_bin("mv")
    # The run ends right before the given move of a source entry.
    stub = _write_exec(
        h.bin_dir / "mv",
        f"""#!/usr/bin/env bash
n=$(( $(cat "{count}") + 1 ))
echo "$n" > "{count}"
if [[ "$n" -eq {move} ]]; then
  kill -{ending} 0
  sleep 5
fi
exec "{real_mv}" "$@"
""",
    )

    assert h.run().returncode != 0
    stub.unlink()
    (h.bin_dir / "mv").symlink_to(real_mv)
    res = h.run()

    assert res.returncode == 0, res.stderr
    assert (h.install_dir / "VERSION").is_file()
    assert not (h.install_dir / ".previous-version").exists()


def test_macos_first_install_stopped_while_the_source_is_copied_to_another_volume_can_be_run_again(
    tmp_path: Path,
) -> None:
    h = _mac(tmp_path)
    real_mv = shutil.which("mv")
    h.remove_bin("mv")
    # Between two volumes `mv` copies file by file. The run ends before pyproject.toml is there.
    stub = _write_exec(
        h.bin_dir / "mv",
        f"""#!/usr/bin/env bash
if [[ "$1" == */source/laptop ]]; then
  mkdir "$2/laptop"
  touch "$2/laptop/config.example.toml"
  kill -HUP 0
  sleep 5
fi
exec "{real_mv}" "$@"
""",
    )

    assert h.run().returncode != 0
    stub.unlink()
    (h.bin_dir / "mv").symlink_to(real_mv)
    res = h.run()

    assert res.returncode == 0, res.stderr


def test_macos_failed_first_install_does_not_mention_an_old_version(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    h.package_step.write_text("fail", encoding="utf-8")

    res = h.run()

    assert res.returncode != 0
    assert "was put back" not in res.stderr
    h.package_step.unlink()
    assert h.run().returncode == 0


@pytest.mark.parametrize("ending", [None, "fail"])
def test_macos_virtualenv_whose_python_is_gone_is_replaced_or_put_back(tmp_path: Path, ending: str | None) -> None:
    h = _mac(tmp_path)
    assert h.run().returncode == 0
    venv = h.install_dir / ".venv"
    (venv / "bin" / "python").unlink()
    (venv / "bin" / "python").symlink_to(tmp_path / "removed-python")
    (venv / "old-environment").touch()
    if ending:
        h.package_step.write_text(ending, encoding="utf-8")

    res = h.run()

    assert (res.returncode == 0) is (ending is None), res.stderr
    assert (venv / "old-environment").exists() is (ending is not None)
    assert not (h.install_dir / ".previous-version").exists()


def test_macos_install_goes_on_without_tailscale_when_nobody_enables_serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = _mac(tmp_path)
    h.set_tailscale(serve_mode="enable-link-wait")
    monkeypatch.setitem(globals(), "INSTALL_SCRIPT", _script_that_waits_one_second_for_tailscale(tmp_path))

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert "Tailscale was still waiting" in res.stderr
    assert "Pasting needs Accessibility" in res.stdout
    assert "Receiver on this Wi-Fi:" in res.stdout


def test_tailscale_not_signed_in_leaves_pairing_on_wifi_only(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    h.set_tailscale(backend_state="NeedsLogin")

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert not any(c.startswith("tailscale serve --bg") for c in h.calls())
    assert "Receiver over Tailscale" not in res.stdout
    assert "Tailscale is not installed or not signed in" in res.stdout


# --- uninstall on macOS and Linux ---------------------------------------------------------


def _linux(tmp_path: Path) -> InstallerHarness:
    """The Linux harness with a faked uname, so it also runs on a macOS CI runner."""
    h = InstallerHarness(tmp_path)
    h.remove_bin("uname")
    _write_exec(h.bin_dir / "uname", "#!/usr/bin/env bash\necho Linux\n")
    return h


def _uninstall(h: InstallerHarness, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(h.bin_dir / "bash"), str(INSTALL_SCRIPT), "--uninstall", *args],
        text=True,
        capture_output=True,
        env=h.env(),
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        timeout=60,
    )


def _service_files(h: InstallerHarness) -> list[Path]:
    if isinstance(h, MacHarness):
        return [h.plist]
    return [h.home / ".config" / "systemd" / "user" / "voice-for-terminal.service"]


def _cache_dir(h: InstallerHarness) -> Path:
    if isinstance(h, MacHarness):
        return h.home / "Library" / "Caches" / "voice-for-terminal"
    return h.home / ".cache" / "voice-for-terminal"


def _log_dir(h: InstallerHarness) -> Path | None:
    return h.home / "Library" / "Logs" / "voice-for-terminal" if isinstance(h, MacHarness) else None


def _install_with_unrelated_data(h: InstallerHarness) -> dict[Path, str]:
    """Install, then add what an uninstall must not touch. Returns those files."""
    unrelated = {
        h.home / ".config" / "other-app" / "config": "mine",
        h.home / ".local" / "share" / "other-app" / "data": "mine",
        h.home / "notes.txt": "mine",
    }
    for path, text in unrelated.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    res = h.run()
    assert res.returncode == 0, res.stderr
    cache = _cache_dir(h)
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "model.bin").write_text("model", encoding="utf-8")
    return unrelated


@pytest.fixture(params=["macos", "linux"])
def installed(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[InstallerHarness, dict[Path, str]]:
    h = _mac(tmp_path) if request.param == "macos" else _linux(tmp_path)
    return h, _install_with_unrelated_data(h)


def test_uninstall_removes_service_and_install_dir_but_keeps_config_certificate_and_token(
    installed: tuple[InstallerHarness, dict[Path, str]],
) -> None:
    h, unrelated = installed
    config_dir = h.home / ".config" / "voice-for-terminal"
    config_file = config_dir / "config.toml"
    config_before = config_file.read_text(encoding="utf-8")
    identity = tls.load_identity(h.tls_dir)
    token = load_config(config_file).token
    assert all(path.exists() for path in _service_files(h))
    h.log_file.unlink()

    res = _uninstall(h)

    assert res.returncode == 0, res.stderr
    assert not any(path.exists() for path in _service_files(h))
    assert not (h.home / ".local" / "share" / "voice-for-terminal").exists()
    assert config_file.read_text(encoding="utf-8") == config_before
    assert tls.load_identity(h.tls_dir) == identity
    assert _cache_dir(h).is_dir()
    for path, text in unrelated.items():
        assert path.read_text(encoding="utf-8") == text
    calls = h.calls()
    if isinstance(h, MacHarness):
        assert f"launchctl bootout {DOMAIN}/{LABEL}" in calls
    else:
        assert "systemctl --user disable --now voice-for-terminal.service" in calls
    assert "tailscale serve --https=443 --set-path=/ off" in calls
    assert "Kept " in res.stdout + res.stderr
    assert token not in res.stdout + res.stderr

    # Installing again needs no new Pairing: same token and certificate.
    again = h.run()
    assert again.returncode == 0, again.stderr
    assert load_config(config_file).token == token
    assert tls.load_identity(h.tls_dir) == identity


def test_uninstall_removes_nothing_while_the_service_cannot_be_stopped(
    installed: tuple[InstallerHarness, dict[Path, str]],
) -> None:
    h, _unrelated = installed
    if isinstance(h, MacHarness):
        h.set_launchctl(unload_checks=-1)
    else:
        h.set_systemctl(user_bus_ok=False)
    _no_sleep(h)

    res = _uninstall(h, "--purge")

    assert res.returncode != 0
    assert "nothing was removed" in res.stderr
    assert "Stopped and removed" not in res.stdout
    assert all(path.exists() for path in _service_files(h))
    assert (h.home / ".local" / "share" / "voice-for-terminal" / ".venv").is_dir()
    assert (h.home / ".config" / "voice-for-terminal" / "config.toml").is_file()
    assert _cache_dir(h).is_dir()


def test_uninstall_lists_what_it_kept_and_a_purge_command_that_needs_no_local_copy(
    installed: tuple[InstallerHarness, dict[Path, str]],
) -> None:
    h, _unrelated = installed
    log_dir = _log_dir(h)
    kept = [h.home / ".config" / "voice-for-terminal", _cache_dir(h), *([log_dir] if log_dir else [])]

    res = _uninstall(h)

    assert res.returncode == 0, res.stderr
    for path in kept:
        assert path.is_dir()
        assert f"Kept {path} " in res.stdout
    assert "/main/install.sh | bash -s -- --uninstall --purge" in res.stdout


def test_linux_purge_removes_benchmark_data_and_says_the_speech_model_stays(tmp_path: Path) -> None:
    h = _linux(tmp_path)
    _install_with_unrelated_data(h)
    shared_model = h.home / ".cache" / "huggingface" / "hub" / "model.bin"
    shared_model.parent.mkdir(parents=True)
    shared_model.write_text("model", encoding="utf-8")

    first = _uninstall(h, "--purge")
    second = _uninstall(h, "--purge")

    assert first.returncode == second.returncode == 0
    assert f"Removed {_cache_dir(h)} (downloaded benchmark data)" in first.stdout
    assert "The speech model stays in the Hugging Face cache" in first.stdout
    assert shared_model.is_file()
    assert "Removed " not in second.stdout


def test_uninstall_purge_removes_everything_the_receiver_owns(
    installed: tuple[InstallerHarness, dict[Path, str]],
) -> None:
    h, unrelated = installed
    _write_exec(h.bin_dir / "ufw", "#!/usr/bin/env bash\nexit 0\n")

    res = _uninstall(h, "--purge")

    assert res.returncode == 0, res.stderr
    assert not any(path.exists() for path in _service_files(h))
    assert not (h.home / ".local" / "share" / "voice-for-terminal").exists()
    assert not (h.home / ".config" / "voice-for-terminal").exists()
    assert not _cache_dir(h).exists()
    log_dir = _log_dir(h)
    if log_dir is not None:
        assert not log_dir.exists()
    for path, text in unrelated.items():
        assert path.read_text(encoding="utf-8") == text
    assert "tailscale serve --https=443 --set-path=/ off" in h.calls()
    if not isinstance(h, MacHarness):
        assert "sudo ufw status numbered" in res.stdout + res.stderr


def test_purge_names_the_folders_behind_links_and_keeps_them(
    installed: tuple[InstallerHarness, dict[Path, str]],
) -> None:
    h, _unrelated = installed
    config_dir = h.home / ".config" / "voice-for-terminal"
    install_dir = h.home / ".local" / "share" / "voice-for-terminal"
    real_config = h.home / "dotfiles" / "voice"
    real_install = h.home / "big-disk" / "voice"
    for link, real in ((config_dir, real_config), (install_dir, real_install)):
        real.parent.mkdir()
        link.rename(real)
        link.symlink_to(real)

    res = _uninstall(h, "--purge")

    assert res.returncode == 0, res.stderr
    assert not config_dir.is_symlink() and not install_dir.is_symlink()
    assert (real_config / "config.toml").is_file()
    assert (real_install / "laptop").is_dir()
    assert f"Removed {config_dir} (" not in res.stdout
    assert f"Removed {install_dir} (" not in res.stdout
    output = res.stdout + res.stderr
    assert f"Removed only the link {config_dir}. The folder behind it, {real_config}, was kept" in output
    assert "It still holds: config, certificate and bearer token." in output
    assert f"Removed only the link {install_dir}. The folder behind it, {real_install}, was kept" in output


def test_purge_names_linked_files_inside_the_config_folder(
    installed: tuple[InstallerHarness, dict[Path, str]],
) -> None:
    h, _unrelated = installed
    config_dir = h.home / ".config" / "voice-for-terminal"
    real_file = h.home / "dotfiles" / "config.toml"
    real_file.parent.mkdir()
    (config_dir / "config.toml").rename(real_file)
    (config_dir / "config.toml").symlink_to(Path("..") / ".." / "dotfiles" / "config.toml")

    res = _uninstall(h, "--purge")

    assert res.returncode == 0, res.stderr
    assert not config_dir.exists()
    assert load_config(real_file).token
    assert f"{config_dir / 'config.toml'} was a link. What it points to was kept: {real_file}" in res.stdout + res.stderr


def test_purge_removes_a_link_whose_folder_is_gone(tmp_path: Path) -> None:
    h = _linux(tmp_path)
    config_dir = h.home / ".config" / "voice-for-terminal"
    config_dir.parent.mkdir()
    config_dir.symlink_to(tmp_path / "gone")

    res = _uninstall(h, "--purge")

    assert res.returncode == 0, res.stderr
    assert not config_dir.is_symlink()
    assert f"Removed the link {config_dir}. The folder it pointed to is not there." in res.stdout


@pytest.mark.parametrize("flavor", ["macos", "linux"])
def test_uninstall_keeps_other_tailscale_paths_and_ports(tmp_path: Path, flavor: str) -> None:
    h = _mac(tmp_path) if flavor == "macos" else _linux(tmp_path)
    host = "test-laptop.example.ts.net"
    h.set_tailscale(
        serve_config={
            "TCP": {"443": {"HTTPS": True}, "8443": {"HTTPS": True}},
            "Web": {
                f"{host}:443": {"Handlers": {"/other": {"Proxy": "http://127.0.0.1:4000"}}},
                f"{host}:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}},
            },
        }
    )
    assert h.run().returncode == 0

    res = _uninstall(h)

    assert res.returncode == 0, res.stderr
    serve = json.loads(h.serve_config_file.read_text(encoding="utf-8"))
    assert "/" not in serve["Web"][f"{host}:443"]["Handlers"]
    assert serve["Web"][f"{host}:443"]["Handlers"]["/other"] == {"Proxy": "http://127.0.0.1:4000"}
    assert serve["Web"][f"{host}:8443"]["Handlers"]["/"] == {"Proxy": "http://127.0.0.1:3000"}


@pytest.mark.parametrize("flavor", ["macos", "linux"])
def test_uninstall_leaves_a_root_route_that_now_belongs_to_another_application(
    tmp_path: Path, flavor: str
) -> None:
    h = _mac(tmp_path) if flavor == "macos" else _linux(tmp_path)
    assert h.run().returncode == 0
    serve = json.loads(h.serve_config_file.read_text(encoding="utf-8"))
    serve["Web"]["test-laptop.example.ts.net:443"]["Handlers"]["/"] = {"Proxy": "http://127.0.0.1:9999"}
    h.serve_config_file.write_text(json.dumps(serve), encoding="utf-8")
    before = h.serve_config_file.read_text(encoding="utf-8")

    res = _uninstall(h)

    assert res.returncode == 0, res.stderr
    assert h.serve_config_file.read_text(encoding="utf-8") == before
    assert not any(c.startswith("tailscale serve --https") for c in h.calls())
    assert not (h.home / ".local" / "share" / "voice-for-terminal").exists()


@pytest.mark.parametrize("flavor", ["macos", "linux"])
def test_uninstall_leaves_a_foreground_route_alone(tmp_path: Path, flavor: str) -> None:
    h = _mac(tmp_path) if flavor == "macos" else _linux(tmp_path)
    assert h.run().returncode == 0
    background = json.loads(h.serve_config_file.read_text(encoding="utf-8"))
    h.serve_config_file.write_text(json.dumps({"Foreground": {"session": background}}), encoding="utf-8")

    res = _uninstall(h)

    assert res.returncode == 0, res.stderr
    assert "runs in the foreground" in res.stderr
    assert not any(c.startswith("tailscale serve --https") for c in h.calls())


@pytest.mark.parametrize("flavor", ["macos", "linux"])
def test_uninstall_without_tailscale_does_not_touch_it(tmp_path: Path, flavor: str) -> None:
    h = _mac(tmp_path) if flavor == "macos" else _linux(tmp_path)
    h.set_tailscale(enabled=False)
    assert h.run().returncode == 0

    res = _uninstall(h)

    assert res.returncode == 0, res.stderr
    assert not (h.home / ".local" / "share" / "voice-for-terminal").exists()


@pytest.mark.parametrize("flavor", ["macos", "linux"])
def test_uninstall_on_a_computer_without_the_receiver_succeeds(tmp_path: Path, flavor: str) -> None:
    h = _mac(tmp_path) if flavor == "macos" else _linux(tmp_path)

    first = _uninstall(h, "--purge")
    second = _uninstall(h)

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert not (h.home / ".local").exists()


@pytest.mark.parametrize("flavor", ["macos", "linux"])
def test_uninstall_refuses_a_directory_that_is_not_the_receiver(tmp_path: Path, flavor: str) -> None:
    h = _mac(tmp_path) if flavor == "macos" else _linux(tmp_path)
    install_dir = h.home / ".local" / "share" / "voice-for-terminal"
    install_dir.mkdir(parents=True)
    (install_dir / "precious.txt").write_text("mine", encoding="utf-8")

    res = _uninstall(h)

    assert res.returncode != 0
    assert "does not look like a /voice for terminal install" in res.stderr
    assert (install_dir / "precious.txt").read_text(encoding="utf-8") == "mine"


@pytest.mark.parametrize("flavor", ["macos", "linux"])
def test_install_and_uninstall_work_the_same_from_any_folder(tmp_path: Path, flavor: str) -> None:
    h = _mac(tmp_path) if flavor == "macos" else _linux(tmp_path)
    h.set_uv(enabled=True)
    project = _project_folder(h)
    (project / "temporary").mkdir()

    for args in ((), (), ("--uninstall",)):
        res = subprocess.run(
            [str(h.bin_dir / "bash"), str(INSTALL_SCRIPT), *args],
            text=True,
            capture_output=True,
            env=h.env({"TMPDIR": "temporary"}),
            cwd=project,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            timeout=60,
        )
        assert res.returncode == 0, res.stderr

    assert "Removed the Tailscale Serve route to this Receiver" in res.stdout


def test_purge_without_uninstall_is_a_usage_error(tmp_path: Path) -> None:
    h = _linux(tmp_path)

    res = subprocess.run(
        [str(h.bin_dir / "bash"), str(INSTALL_SCRIPT), "--purge"],
        text=True,
        capture_output=True,
        env=h.env(),
        stdin=subprocess.DEVNULL,
        timeout=30,
    )

    assert res.returncode == 2
    assert "--purge only works together with --uninstall" in res.stderr


def test_help_documents_both_uninstall_flags(tmp_path: Path) -> None:
    h = _linux(tmp_path)

    res = subprocess.run(
        [str(h.bin_dir / "bash"), str(INSTALL_SCRIPT), "--help"],
        text=True,
        capture_output=True,
        env=h.env(),
        stdin=subprocess.DEVNULL,
        timeout=30,
    )

    assert res.returncode == 0
    assert "install.sh --uninstall\n" in res.stdout
    assert "install.sh --uninstall --purge\n" in res.stdout
    assert "keeps" in res.stdout.lower()
    assert "macOS" in res.stdout


def test_linux_install_summary_documents_both_uninstall_flags(tmp_path: Path) -> None:
    h = _linux(tmp_path)

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert "install.sh --uninstall " in res.stdout
    assert "install.sh --uninstall --purge" in res.stdout


def _run_with_terminal(h: MacHarness, typed: str, *, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    """Run install.sh with a terminal on stdin; `typed` is what the person types."""
    master, slave = pty.openpty()
    with os.fdopen(master, "r+b", buffering=0) as terminal, os.fdopen(slave, "rb", buffering=0) as stdin:
        # macOS drains a session leader's controlling terminal on exit. Only stdin uses the
        # PTY here, so prevent input echo from queuing output that nobody reads.
        attrs = termios.tcgetattr(stdin)
        attrs[3] &= ~(termios.ECHO | termios.ECHONL)
        termios.tcsetattr(stdin, termios.TCSANOW, attrs)
        terminal.write(typed.encode())
        with subprocess.Popen(
            [str(h.bin_dir / "bash"), str(INSTALL_SCRIPT)],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=h.env(),
            stdin=stdin,
            start_new_session=True,
        ) as proc:
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                raise
            finally:
                # Close before Popen waits: even SIGKILL cannot bypass macOS's exit drain.
                terminal.close()
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def test_terminal_timeout_stops_installer_children(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    fifo = h.state_dir / "child-output"
    os.mkfifo(fifo)
    h.remove_bin("uname")
    _write_exec(
        h.bin_dir / "uname",
        f"""#!{sys.executable}
import os
import signal
import time
signal.signal(signal.SIGHUP, signal.SIG_IGN)
with open({str(fifo)!r}, "wb", buffering=0) as output:
    if os.fork():
        output.write(b"ready")
    time.sleep(30)
""",
    )

    with os.fdopen(os.open(fifo, os.O_RDONLY | os.O_NONBLOCK), "rb", buffering=0) as output:
        started = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            _run_with_terminal(h, "2\n", timeout=5)
        assert time.monotonic() - started < 20, "timeout waited for the 30-second command to finish"

        # POSIX delivers FIFO EOF only after every writer closes. Killing only bash leaves
        # the command and its child alive. Wait for EOF to allow their exit to complete.
        assert output.read(5) == b"ready"
        assert select.select([output], [], [], 5)[0], "installer descendants survived the timeout"
        assert output.read(1) == b""


def _shortcut(h: MacHarness) -> str:
    return load_config(h.config_dir / "config.toml").start_dictation_shortcut


def test_noninteractive_install_saves_the_default_start_dictation_shortcut(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    res = h.run()
    assert res.returncode == 0, res.stderr
    assert _shortcut(h) == "cmd+ctrl+v"
    assert 'start_dictation_shortcut = "cmd+ctrl+v"' in (h.config_dir / "config.toml").read_text(encoding="utf-8")
    assert "no terminal to ask on, so using the default" in res.stdout
    assert "ntfy_topic_url" in res.stdout + res.stderr


def test_interactive_install_offers_five_choices_plus_skip_and_saves_the_pick(tmp_path: Path) -> None:
    h = _mac(tmp_path)
    res = _run_with_terminal(h, "2\n")
    assert res.returncode == 0, res.stderr
    menu = [line for line in res.stdout.splitlines() if line.lstrip()[:2] in {f"{n})" for n in range(1, 6)}]
    assert len(menu) == 5
    assert "(default)" in menu[0] and "Cmd+Ctrl+V" in menu[0]
    assert "s) Skip" in res.stdout
    assert _shortcut(h) == "cmd+ctrl+b"


@pytest.mark.parametrize(("typed", "saved"), [("\n", "cmd+ctrl+v"), ("s\n", ""), ("9\nx\n5\n", "cmd+ctrl+y")])
def test_interactive_install_default_skip_and_retry(tmp_path: Path, typed: str, saved: str) -> None:
    h = _mac(tmp_path)
    res = _run_with_terminal(h, typed)
    assert res.returncode == 0, res.stderr
    assert _shortcut(h) == saved


@pytest.mark.parametrize("existing", ['start_dictation_shortcut = "ctrl+alt+v"', 'start_dictation_shortcut = ""'])
def test_upgrade_keeps_the_saved_start_dictation_choice(tmp_path: Path, existing: str) -> None:
    h = _mac(tmp_path)
    assert h.run().returncode == 0
    config_file = h.config_dir / "config.toml"
    text = config_file.read_text(encoding="utf-8").replace('start_dictation_shortcut = "cmd+ctrl+v"', existing)
    config_file.write_text(text, encoding="utf-8")

    res = _run_with_terminal(h, "2\n")

    assert res.returncode == 0, res.stderr
    assert config_file.read_text(encoding="utf-8") == text
    assert "keeping the choice saved" in res.stdout
    assert "Cmd+Ctrl+V" not in res.stdout
