"""Automated tests for the root install.sh script using isolated HOME and stubs."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pty
import shutil
import signal
import stat
import subprocess
import sys
import termios
import threading
import tomllib

import pytest

from voice_for_terminal import tls
from voice_for_terminal.config import load_config
from voice_for_terminal.linux_shortcut import hyprland_keys


REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALL_SCRIPT = REPO_ROOT / "install.sh"

# Real host coreutils safe to expose inside the isolated test PATH.
CORE_BINARIES = (
    "awk",
    "basename",
    "bash",
    "cat",
    "chmod",
    "cp",
    "date",
    "dirname",
    "env",
    "git",
    "grep",
    "head",
    "id",
    "ln",
    "ls",
    "mkdir",
    "mktemp",
    "mv",
    "readlink",
    "rm",
    "rmdir",
    "sed",
    "sh",
    "sleep",
    "tail",
    "tee",
    "touch",
    "tr",
    "uname",
)

ENABLE_SERVE_LINK = "https://login.tailscale.com/f/serve?node=nTestNode123"
SPEED_ESTIMATE = "Expected speed: about 1.2 s per typical Dictation (timed on the bundled 6-second sample Clip)."


def _write_exec(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
    return path


def _create_local_origin_repo(tmp_path: Path) -> Path:
    """Create a local git repo containing the files install.sh expects."""
    origin = tmp_path / "origin-repo"
    (origin / "laptop" / "systemd").mkdir(parents=True)
    shutil.copy2(
        REPO_ROOT / "laptop" / "config.example.toml",
        origin / "laptop" / "config.example.toml",
    )
    shutil.copy2(
        REPO_ROOT / "laptop" / "systemd" / "voice-for-terminal.service",
        origin / "laptop" / "systemd" / "voice-for-terminal.service",
    )
    shutil.copy2(
        REPO_ROOT / "laptop" / "pyproject.toml",
        origin / "laptop" / "pyproject.toml",
    )
    (origin / "VERSION").write_text("1\n", encoding="utf-8")

    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", "init", "-b", "main", str(origin)], check=True, env=git_env, capture_output=True)
    subprocess.run(["git", "-C", str(origin), "add", "."], check=True, env=git_env, capture_output=True)
    subprocess.run(
        ["git", "-C", str(origin), "commit", "-m", "initial"],
        check=True,
        env=git_env,
        capture_output=True,
    )
    return origin


class InstallerHarness:
    """Isolated HOME, local origin repo, and stubbed system commands."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.bin_dir = tmp_path / "bin"
        self.bin_dir.mkdir()
        self.state_dir = tmp_path / "stub-state"
        self.state_dir.mkdir()
        self.log_file = self.state_dir / "calls.log"
        self.service_started_flag = self.state_dir / "service-started"
        self.origin = _create_local_origin_repo(tmp_path)

        for name in CORE_BINARIES:
            real = shutil.which(name)
            if real:
                (self.bin_dir / name).symlink_to(real)

        # The Receiver's Python reads these ufw settings instead of the computer's own.
        self.python_dir = tmp_path / "python"
        self.python_dir.mkdir()
        self.ufw_conf = self.state_dir / "ufw.conf"
        self.ufw_conf.write_text("ENABLED=yes\n", encoding="utf-8")
        (self.python_dir / "sitecustomize.py").write_text(
            "import builtins\n"
            "real_open = builtins.open\n"
            "def open_with_own_ufw_conf(file, *args, **kwargs):\n"
            f"    return real_open({str(self.ufw_conf)!r} if file == '/etc/ufw/ufw.conf' else file, *args, **kwargs)\n"
            "builtins.open = open_with_own_ufw_conf\n",
            encoding="utf-8",
        )

        # Default stubs for a healthy CPU-only Wayland + uv + Tailscale machine.
        self.set_paste_tool("omarchy")
        self.set_nvidia(present=False)
        self.set_uv(enabled=True)
        self.set_python3(enabled=True)
        self.set_systemctl()
        self.set_tailscale()
        self.set_sudo(passwordless=True)
        self.set_curl(ok_after=1)

    @property
    def tls_dir(self) -> Path:
        return self.home / ".config" / "voice-for-terminal" / "tls"

    def remove_bin(self, name: str) -> None:
        target = self.bin_dir / name
        if target.exists() or target.is_symlink():
            target.unlink()

    def set_paste_tool(self, kind: str) -> None:
        for name in ("omarchy-clipboard-paste-text", "wl-copy", "wtype"):
            self.remove_bin(name)
        if kind == "omarchy":
            _write_exec(self.bin_dir / "omarchy-clipboard-paste-text", "#!/usr/bin/env bash\nexit 0\n")
        elif kind == "wayland":
            _write_exec(self.bin_dir / "wl-copy", "#!/usr/bin/env bash\nexit 0\n")
            _write_exec(self.bin_dir / "wtype", "#!/usr/bin/env bash\nexit 0\n")
        elif kind == "wl-copy-only":
            _write_exec(self.bin_dir / "wl-copy", "#!/usr/bin/env bash\nexit 0\n")
        elif kind == "wtype-only":
            _write_exec(self.bin_dir / "wtype", "#!/usr/bin/env bash\nexit 0\n")
        elif kind == "none":
            pass
        else:
            raise ValueError(f"Unknown paste tool kind: {kind}")

    def set_nvidia(self, *, present: bool) -> None:
        rc = 0 if present else 1
        _write_exec(
            self.bin_dir / "nvidia-smi",
            f"#!/usr/bin/env bash\nexit {rc}\n",
        )

    def set_uv(self, *, enabled: bool) -> None:
        self.remove_bin("uv")
        if not enabled:
            return
        laptop_dir = REPO_ROOT / "laptop"
        _write_exec(
            self.bin_dir / "uv",
            f"""#!/usr/bin/env bash
set -euo pipefail
echo "uv $*" >> "{self.log_file}"
case "${{1:-}}" in
  venv)
    venv_dir="${{@: -1}}"
    if [[ -e "$venv_dir" || -L "$venv_dir" ]]; then
      echo "error: Failed to create virtual environment" >&2
      echo "  Caused by: A virtual environment already exists at $venv_dir" >&2
      exit 2
    fi
    mkdir -p "$venv_dir/bin"
    cat > "$venv_dir/bin/python" <<'VENVPY'
#!/usr/bin/env bash
echo "venv-python $*" >> "{self.log_file}"
PYTHONPATH="{self.python_dir}:{laptop_dir}" exec "{sys.executable}" "$@"
VENVPY
    chmod +x "$venv_dir/bin/python"
    ;;
  pip)
    {self.package_step_stub()}
    py_path=""
    prev=""
    for arg in "$@"; do
      if [[ "$prev" == "--python" ]]; then
        py_path="$arg"
        break
      fi
      prev="$arg"
    done
    if [[ -n "$py_path" ]]; then
      bin_dir="$(dirname "$py_path")"
      cat > "$bin_dir/voice-for-terminal-pair" <<'PAIR'
#!/usr/bin/env bash
set -euo pipefail
echo "voice-for-terminal-pair $*" >> "{self.log_file}"
PYTHONPATH="{laptop_dir}" exec "{sys.executable}" -m voice_for_terminal.pair "$@"
PAIR
      chmod +x "$bin_dir/voice-for-terminal-pair"
      cat > "$bin_dir/voice-for-terminal-speed" <<'SPEED'
{self.speed_stub()}
SPEED
      chmod +x "$bin_dir/voice-for-terminal-speed"
    fi
    ;;
  *)
    exit 1
    ;;
esac
""",
        )

    @property
    def package_step(self) -> Path:
        """Write "fail", "interrupt" or "kill" here to end the next package install that way.

        "fail-old" fails only in a virtualenv marked with `old-environment`, and
        "caught-interrupt" catches Ctrl+C and exits with 1, like pip.
        Like a real one that ends halfway, it has by then removed a package that was there.
        """
        return self.state_dir / "package-step"

    def package_step_stub(self) -> str:
        venv = self.home / ".local" / "share" / "voice-for-terminal" / ".venv"
        package = venv / "old-package"
        return f"""[[ ! -e "{self.package_step}" ]] || rm -f "{package}"
case "$(cat "{self.package_step}" 2>/dev/null)" in
  kill) kill -KILL 0 ;;
  fail) echo "error: Failed to fetch the package index" >&2; exit 1 ;;
  fail-old) if [[ -e "{venv / 'old-environment'}" ]]; then echo "error: Failed to read metadata" >&2; exit 2; fi ;;
  caught-interrupt) trap 'exit 1' INT; kill -INT 0; sleep 5; exit 1 ;;
  interrupt) kill -INT 0; sleep 5; exit 1 ;;  # what Ctrl+C does: every process of the run gets it
esac"""

    def commit_to_origin(self, message: str) -> None:
        git = ["git", "-C", str(self.origin), "-c", "user.name=Test", "-c", "user.email=test@example.com"]
        subprocess.run([*git, "add", "-A"], check=True, capture_output=True)
        subprocess.run([*git, "commit", "-m", message], check=True, capture_output=True)

    def speed_stub(self) -> str:
        """Speed command stub: prints the estimate, or fails when speed-fails exists."""
        fail_flag = self.state_dir / "speed-fails"
        return f"""#!/usr/bin/env bash
echo "voice-for-terminal-speed $*" >> "{self.log_file}"
if [[ -f "{fail_flag}" ]]; then
  echo "voice-for-terminal-speed: Failed to initialize Whisper model" >&2
  exit 1
fi
echo "{SPEED_ESTIMATE}"
"""

    def set_python3(self, *, enabled: bool, fake_old_version: bool = False) -> None:
        self.remove_bin("python3")
        if not enabled:
            return
        if fake_old_version:
            _write_exec(
                self.bin_dir / "python3",
                "#!/usr/bin/env bash\nexit 1\n",
            )
            return
        laptop_dir = REPO_ROOT / "laptop"
        _write_exec(
            self.bin_dir / "python3",
            f"""#!/usr/bin/env bash
set -euo pipefail
if [[ "${{1:-}}" == "-m" && "${{2:-}}" == "venv" ]]; then
  echo "python3 $*" >> "{self.log_file}"
  venv_dir="$3"
  mkdir -p "$venv_dir/bin"
  cat > "$venv_dir/bin/python" <<'INNER'
#!/usr/bin/env bash
set -euo pipefail
if [[ "${{1:-}}" == "-m" && "${{2:-}}" == "pip" ]]; then
  echo "venv-pip $*" >> "{self.log_file}"
  if [[ "${{3:-}}" == "--version" ]]; then
    exit 0
  fi
  {self.package_step_stub()}
  bin_dir="$(dirname "$0")"
  cat > "$bin_dir/voice-for-terminal-pair" <<'PAIR'
#!/usr/bin/env bash
set -euo pipefail
echo "voice-for-terminal-pair $*" >> "{self.log_file}"
PYTHONPATH="{laptop_dir}" exec "{sys.executable}" -m voice_for_terminal.pair "$@"
PAIR
  chmod +x "$bin_dir/voice-for-terminal-pair"
  cat > "$bin_dir/voice-for-terminal-speed" <<'SPEED'
{self.speed_stub()}
SPEED
  chmod +x "$bin_dir/voice-for-terminal-speed"
  exit 0
fi
PYTHONPATH="{self.python_dir}:{laptop_dir}" exec "{sys.executable}" "$@"
INNER
  chmod +x "$venv_dir/bin/python"
  exit 0
fi
exec "{sys.executable}" "$@"
""",
        )

    def set_systemctl(
        self,
        *,
        enabled: bool = True,
        user_bus_ok: bool = True,
        wayland_in_env: bool = True,
        crash_looping: bool = False,
        stopped: bool = False,
        active_services: tuple[str, ...] = (),
    ) -> None:
        """Configure stubbed systemctl behavior.

        crash_looping models voice-for-terminal.service with Restart=on-failure and
        RestartSec=3 crashing on start: systemd keeps restarting it (NRestarts
        grows) and it never reaches the failed state.

        stopped models the service exiting cleanly after it was started, which
        Restart=on-failure does not restart.

        active_services names units that `systemctl is-active` reports as active
        (for example "ufw").
        """
        self.remove_bin("systemctl")
        if not enabled:
            return
        show_env_rc = 0 if user_bus_ok else 1
        show_env_out = "WAYLAND_DISPLAY=wayland-1" if wayland_in_env else "PATH=/usr/bin"
        n_restarts = 2 if crash_looping else 0
        active_state, sub_state = "active", "running"
        if crash_looping:
            active_state, sub_state = "activating", "auto-restart"
        elif stopped:
            active_state, sub_state = "inactive", "dead"
        _write_exec(
            self.bin_dir / "systemctl",
            f"""#!/usr/bin/env bash
echo "systemctl $*" >> "{self.log_file}"
if [[ "${{1:-}}" == "--user" && {show_env_rc} -ne 0 ]]; then
  echo "Failed to connect to user scope bus" >&2
  exit 1
fi
for arg in "$@"; do
  case "$arg" in
    show-environment)
      if [[ {show_env_rc} -eq 0 ]]; then
        printf '%s\\n' "{show_env_out}"
      fi
      exit {show_env_rc}
      ;;
    is-active)
      if [[ " {" ".join(active_services)} " == *" ${{@: -1}} "* ]]; then
        echo active
        exit 0
      fi
      echo inactive
      exit 3
      ;;
    is-failed)
      exit 1
      ;;
    disable|stop)
      rm -f "{self.service_started_flag}"
      exit 0
      ;;
    restart)
      touch "{self.service_started_flag}"
      exit 0
      ;;
    NRestarts)
      printf '%s\\n' "{n_restarts}"
      exit 0
      ;;
    ActiveState)
      if [[ ! -f "{self.service_started_flag}" ]]; then
        echo inactive
        exit 0
      fi
      printf '%s\\n' "{active_state}"
      exit 0
      ;;
    SubState)
      printf '%s\\n' "{sub_state}"
      exit 0
      ;;
  esac
done
exit 0
""",
        )

    def set_sudo(self, *, enabled: bool = True, passwordless: bool = True) -> None:
        self.remove_bin("sudo")
        if not enabled:
            return
        n_rc = 0 if passwordless else 1
        _write_exec(
            self.bin_dir / "sudo",
            f"""#!/usr/bin/env bash
echo "sudo $*" >> "{self.log_file}"
if [[ "${{1:-}}" == "-n" && "${{2:-}}" == "true" ]]; then
  exit {n_rc}
fi
exec "$@"
""",
        )

    def set_tailscale(
        self,
        *,
        enabled: bool = True,
        backend_state: str = "Running",
        status_rc: int = 0,
        dns_name: str = "test-laptop.example.ts.net.",
        serve_mode: str = "ok",
        serve_config: dict | None = None,
        operator_serve_config: dict | None = None,
    ) -> None:
        """Configure stubbed tailscale behavior.

        serve_mode:
          - "ok": tailscale serve --bg succeeds immediately
          - "needs-operator": fails until `tailscale set --operator=...` runs
          - "https-disabled": fails with HTTPS certificates not enabled error
          - "enable-link-exit0": like real Tailscale when Serve is not enabled and
            it does not wait: prints the enable link to stdout and exits 0
            without creating a route
          - "enable-link-wait": like real Tailscale when Serve is not enabled and
            it waits: prints the enable link to stdout, then blocks until the
            user enables Serve (the `serve_enabled_flag` file appears)
        """
        self.remove_bin("tailscale")
        if not enabled:
            return

        op_flag = self.state_dir / "ts-operator-granted"
        if op_flag.exists():
            op_flag.unlink()

        self.serve_enabled_flag = self.state_dir / "ts-serve-enabled"
        if self.serve_enabled_flag.exists():
            self.serve_enabled_flag.unlink()

        self.serve_config_file = self.state_dir / "ts-serve-config.json"
        self.serve_config_file.write_text(json.dumps(serve_config or {}), encoding="utf-8")
        operator_config_file = self.state_dir / "ts-operator-config.json"
        operator_config_file.write_text(json.dumps(operator_serve_config), encoding="utf-8")

        status_payload = json.dumps(
            {
                "BackendState": backend_state,
                "Self": {"DNSName": dns_name},
            }
        )
        host_no_dot = dns_name.rstrip(".")

        _write_exec(
            self.bin_dir / "tailscale",
            f"""#!/usr/bin/env bash
set -euo pipefail
echo "tailscale $*" >> "{self.log_file}"
cmd="${{1:-}}"
shift || true

case "$cmd" in
  status)
    if [[ {status_rc} -ne 0 ]]; then
      echo "failed to connect to local tailscaled" >&2
      exit {status_rc}
    fi
    printf '%s\\n' '{status_payload}'
    ;;
  set)
    for arg in "$@"; do
      if [[ "$arg" == --operator=* ]]; then
        touch "{op_flag}"
        if [[ '{operator_serve_config is not None}' == True ]]; then
          cp "{operator_config_file}" "{self.serve_config_file}"
        fi
        exit 0
      fi
    done
    exit 0
    ;;
  serve)
    sub="${{1:-}}"
    if [[ "$sub" == "status" ]]; then
      if [[ "{serve_mode}" == "status-error" ]]; then
        echo 'failed to read serve config' >&2
        exit 1
      fi
      if [[ "${{2:-}}" == "--json" ]]; then
        if [[ "{serve_mode}" == "status-invalid" ]]; then
          echo 'invalid JSON'
        else
          cat "{self.serve_config_file}"
        fi
        exit 0
      fi
      "{sys.executable}" - "{self.serve_config_file}" <<'STATUS'
import json
import sys

with open(sys.argv[1]) as f:
    config = json.load(f)
for host_port, web in config.get("Web", {{}}).items():
    host, port = host_port.rsplit(":", 1)
    https = config.get("TCP", {{}}).get(port, {{}}).get("HTTPS", False)
    scheme = "https" if https else "http"
    suffix = "" if port == ("443" if https else "80") else f":{{port}}"
    print(f"{{scheme}}://{{host}}{{suffix}} (tailnet only)")
    for path, handler in web["Handlers"].items():
        print(f"|-- {{path}} proxy {{handler.get('Proxy', '')}}")
STATUS
      exit 0
    fi

    if [[ "{serve_mode}" == "needs-operator" && ! -f "{op_flag}" ]]; then
      cat >&2 <<'ERR'
Access denied: serve config denied

You can allow the current user to run `tailscale serve` without sudo by running:
  sudo tailscale set --operator=$USER
ERR
      exit 1
    fi

    if [[ "{serve_mode}" == "https-disabled" ]]; then
      cat >&2 <<'ERR'
HTTPS is not enabled on your tailnet.
Enable HTTPS certificates in the Tailscale admin console: https://login.tailscale.com/admin/dns
ERR
      exit 1
    fi

    if [[ "{serve_mode}" == enable-link-* ]]; then
      printf 'Serve is not enabled on your tailnet.\\nTo enable, visit:\\n\\n         {ENABLE_SERVE_LINK}\\n\\n'
      if [[ "{serve_mode}" == "enable-link-exit0" ]]; then
        exit 0
      fi
      printf 'Waiting for Serve to be enabled...\\n'
      for ((i = 0; i < 600; i++)); do
        [[ -f "{self.serve_enabled_flag}" ]] && break
        sleep 0.1
      done
      [[ -f "{self.serve_enabled_flag}" ]] || exit 1
    fi

    if [[ "${{@: -1}}" == "off" ]]; then
      "{sys.executable}" - "{self.serve_config_file}" <<'OFF'
import json
import sys

with open(sys.argv[1]) as f:
    config = json.load(f)
for host_port, web in config.get("Web", {{}}).items():
    if host_port.endswith(":443"):
        web["Handlers"].pop("/", None)
with open(sys.argv[1], "w") as f:
    json.dump(config, f)
OFF
      exit 0
    fi

    target="${{@: -1}}"
    "{sys.executable}" - "{self.serve_config_file}" "$target" <<'SAVE'
import json
import sys

with open(sys.argv[1]) as f:
    config = json.load(f)
config.setdefault("TCP", {{}})["443"] = {{"HTTPS": True}}
web = config.setdefault("Web", {{}}).setdefault("{host_no_dot}:443", {{"Handlers": {{}}}})
web["Handlers"]["/"] = {{"Proxy": sys.argv[2]}}
config.get("AllowFunnel", {{}}).pop("{host_no_dot}:443", None)
with open(sys.argv[1], "w") as f:
    json.dump(config, f)
SAVE
    printf 'Available within your tailnet:\\n\\nhttps://{host_no_dot}/\\n|-- proxy %s\\n' "$target"
    ;;
  *)
    exit 1
    ;;
esac
""",
        )

    def set_curl(self, *, ok_after: int = 1, use_real: bool = False, stale_receiver: bool = False) -> None:
        """Configure stubbed curl; /health answers only once the service was started.

        stale_receiver models another Receiver that owns the port and answers
        whether or not the service is started.
        """
        self.remove_bin("curl")
        if use_real:
            real_curl = shutil.which("curl")
            assert real_curl is not None
            (self.bin_dir / "curl").symlink_to(real_curl)
            return

        counter_file = self.state_dir / "curl-count"
        if counter_file.exists():
            counter_file.unlink()

        _write_exec(
            self.bin_dir / "curl",
            f"""#!/usr/bin/env bash
echo "curl $*" >> "{self.log_file}"
if [[ "{stale_receiver}" != True && ! -f "{self.service_started_flag}" ]]; then
  exit 7
fi
count=0
if [[ -f "{counter_file}" ]]; then
  count="$(cat "{counter_file}")"
fi
count=$((count + 1))
printf '%s' "$count" > "{counter_file}"
if [[ "{ok_after}" -gt 0 && "$count" -ge "{ok_after}" ]]; then
  printf '{{"ok": true}}\\n'
  exit 0
fi
exit 7
""",
        )

    def env(self, extra_env: dict[str, str] | None = None) -> dict[str, str]:
        env = {
            "HOME": str(self.home),
            "USER": "testuser",
            # bash fills in the login shell of the real user when this is not set.
            "SHELL": "/bin/sh",
            "PATH": str(self.bin_dir),
            "WAYLAND_DISPLAY": "wayland-1",
            "XDG_SESSION_TYPE": "wayland",
            "VOICE_FOR_TERMINAL_REPO_URL": str(self.origin),
            "VOICE_FOR_TERMINAL_HEALTH_TIMEOUT": "5",
            "VOICE_FOR_TERMINAL_HEALTH_INTERVAL": "0",
        }
        if extra_env:
            for key, value in extra_env.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = value
        return env

    def run(
        self,
        *,
        piped: bool = False,
        extra_env: dict[str, str] | None = None,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = self.env(extra_env)
        if piped:
            return subprocess.run(
                ["bash"],
                input=INSTALL_SCRIPT.read_text(encoding="utf-8"),
                text=True,
                capture_output=True,
                env=env,
                cwd=cwd,
                start_new_session=True,
                timeout=30,
            )

        return subprocess.run(
            ["bash", str(INSTALL_SCRIPT)],
            text=True,
            capture_output=True,
            env=env,
            cwd=cwd,
            start_new_session=True,
            timeout=30,
            # A test run started in the background ignores Ctrl+C, and its children would too.
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )

    def run_with_terminal(
        self,
        typed: str,
        *,
        timeout: float = 60,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run install.sh with a terminal on stdin; `typed` is what the person types."""
        command = [str(self.bin_dir / "bash"), str(INSTALL_SCRIPT)]
        master, slave = pty.openpty()
        with os.fdopen(master, "r+b", buffering=0) as terminal, os.fdopen(slave, "rb", buffering=0) as stdin:
            # Only stdin uses the PTY here; prevent input echo from queuing unread output.
            attrs = termios.tcgetattr(stdin)
            attrs[3] &= ~(termios.ECHO | termios.ECHONL)
            termios.tcsetattr(stdin, termios.TCSANOW, attrs)
            terminal.write(typed.encode())
            with subprocess.Popen(
                command,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=self.env(extra_env),
                start_new_session=True,
            ) as proc:
                try:
                    stdout, stderr = proc.communicate(timeout=timeout)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    raise
                finally:
                    # Close before Popen waits so an exit drain cannot block on an open master.
                    terminal.close()
        return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)

    def run_piped_on_terminal(
        self,
        typed: str,
        *,
        timeout: float = 60,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run `curl ... | bash` in a terminal window: the script is on stdin, and both the
        output and /dev/tty are the terminal. `typed` is what the person types."""
        on_terminal = (
            "import fcntl, os, sys, termios\n"
            "fcntl.ioctl(1, termios.TIOCSCTTY, 0)\n"
            "os.execv(sys.argv[1], sys.argv[1:])\n"
        )
        command = [sys.executable, "-c", on_terminal, str(self.bin_dir / "bash")]
        master, slave = pty.openpty()
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~(termios.ECHO | termios.ECHONL)
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        os.write(master, typed.encode())
        output = bytearray()

        def read_terminal() -> None:
            # Linux reports EIO, and macOS end of file, once nothing has the terminal open.
            try:
                while chunk := os.read(master, 65536):
                    output.extend(chunk)
            except OSError:
                pass

        with INSTALL_SCRIPT.open("rb") as script, subprocess.Popen(
            command,
            stdin=script,
            stdout=slave,
            stderr=slave,
            env=self.env(extra_env),
            start_new_session=True,
        ) as proc:
            os.close(slave)
            reader = threading.Thread(target=read_terminal, daemon=True)
            reader.start()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                raise
            finally:
                reader.join(timeout=10)
                os.close(master)
        text = output.decode("utf-8").replace("\r\n", "\n")
        return subprocess.CompletedProcess(command, proc.returncode, text, "")

    def calls(self) -> list[str]:
        if not self.log_file.exists():
            return []
        return self.log_file.read_text(encoding="utf-8").splitlines()


def test_fresh_install_cpu_piped_stdin(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_curl(ok_after=3)

    res = h.run(piped=True)
    assert res.returncode == 0, res.stderr

    install_dir = h.home / ".local" / "share" / "voice-for-terminal"
    config_file = h.home / ".config" / "voice-for-terminal" / "config.toml"
    unit_file = h.home / ".config" / "systemd" / "user" / "voice-for-terminal.service"

    assert (install_dir / ".git").is_dir()
    assert config_file.is_file()
    assert stat.S_IMODE(config_file.stat().st_mode) == 0o600

    cfg = load_config(config_file)
    cfg.validate_for_server()
    assert len(cfg.token) == 64
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 8765
    written = tomllib.loads(config_file.read_text(encoding="utf-8"))
    assert written["ntfy_click_url"] == "voice-for-terminal://dictate"
    output = res.stdout + res.stderr
    assert "shortcuts://" not in output
    assert "Shortcut" not in output

    assert unit_file.read_text(encoding="utf-8") == (
        REPO_ROOT / "laptop" / "systemd" / "voice-for-terminal.service"
    ).read_text(encoding="utf-8")

    calls = h.calls()
    assert any(c == f"uv venv --python 3.12 {install_dir / '.venv'}" for c in calls)
    assert any(
        c == f"uv pip install --python {install_dir / '.venv' / 'bin' / 'python'} -e {install_dir / 'laptop'}"
        for c in calls
    )
    assert not any("[cuda]" in c for c in calls)
    assert not any(c.startswith("sudo ") for c in calls)
    assert "systemctl --user daemon-reload" in calls
    assert "systemctl --user enable voice-for-terminal.service" in calls
    assert "systemctl --user restart voice-for-terminal.service" in calls
    assert "tailscale serve --bg http://127.0.0.1:8765" in calls

    identity = tls.load_identity(h.tls_dir)
    assert identity is not None
    assert f"Receiver on this Wi-Fi: https://{identity.hostname}:8766" in res.stdout
    assert f"(SHA-256): {identity.fingerprint}" in res.stdout
    assert "Receiver over Tailscale (for use away from this Wi-Fi): https://test-laptop.example.ts.net" in res.stdout
    assert any(ch in res.stdout for ch in ("▀", "▄", "█"))
    assert cfg.token not in res.stdout
    assert cfg.token not in res.stderr
    assert "--show-token" in res.stdout
    assert f"voice-for-terminal-pair --config {config_file}" in calls
    assert res.stdout.index("Receiver on this Wi-Fi:") < res.stdout.index(
        "/voice for terminal laptop receiver is ready."
    )
    assert f"voice-for-terminal-speed --config {config_file}" in calls
    assert res.stdout.index(SPEED_ESTIMATE) < res.stdout.index("Receiver on this Wi-Fi:")
    assert "same Wi-Fi" in res.stdout
    assert "Tailscale is set up too" in res.stdout
    assert stat.S_IMODE(identity.key_path.stat().st_mode) == 0o600
    assert not any("tailscale" in line.lower() for line in res.stderr.splitlines() if "ERROR" in line)

    assert any(c.startswith("venv-python ") for c in calls)
    assert not any(cfg.token in c for c in calls)


def test_failed_speed_estimate_warns_and_still_shows_pairing_qr(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    (h.state_dir / "speed-fails").touch()

    res = h.run()
    assert res.returncode == 0, res.stderr

    speed_bin = h.home / ".local" / "share" / "voice-for-terminal" / ".venv" / "bin" / "voice-for-terminal-speed"
    assert f"Could not measure the expected speed. Try again later with: {speed_bin}" in res.stderr
    assert SPEED_ESTIMATE not in res.stdout
    assert "Receiver on this Wi-Fi:" in res.stdout


def test_fresh_install_cuda_when_nvidia_driver_present(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_nvidia(present=True)

    res = h.run()
    assert res.returncode == 0, res.stderr

    install_dir = h.home / ".local" / "share" / "voice-for-terminal"
    calls = h.calls()
    assert any(
        c == f"uv pip install --python {install_dir / '.venv' / 'bin' / 'python'} -e {install_dir / 'laptop[cuda]'}"
        for c in calls
    )


def test_fresh_install_falls_back_to_python3_venv_without_uv(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_uv(enabled=False)
    h.set_paste_tool("wayland")

    res = h.run()
    assert res.returncode == 0, res.stderr

    install_dir = h.home / ".local" / "share" / "voice-for-terminal"
    calls = h.calls()
    assert any(c == f"python3 -m venv {install_dir / '.venv'}" for c in calls)
    assert any(c == f"venv-pip -m pip install -e {install_dir / 'laptop'}" for c in calls)

    cfg = load_config(h.home / ".config" / "voice-for-terminal" / "config.toml")
    cfg.validate_for_server()
    assert len(cfg.token) == 64


def test_upgrade_in_place_keeps_existing_config_and_custom_port(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    config_file = h.home / ".config" / "voice-for-terminal" / "config.toml"
    config_file.parent.mkdir(parents=True)
    custom_content = (
        "# User custom comment\n"
        'token = "existing-user-secret-token"\n'
        'host = "127.0.0.1"\n'
        "port = 8777\n"
    )
    config_file.write_text(custom_content, encoding="utf-8")
    config_file.chmod(0o600)
    first = h.run()
    assert first.returncode == 0, first.stderr
    first_identity = tls.load_identity(h.tls_dir)
    assert first_identity is not None

    # Push a new commit in the local origin repo so upgrade pulls it.
    (h.origin / "VERSION").write_text("2\n", encoding="utf-8")
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", "-C", str(h.origin), "add", "VERSION"], check=True, env=git_env)
    subprocess.run(["git", "-C", str(h.origin), "commit", "-m", "v2"], check=True, env=git_env, capture_output=True)

    h.log_file.unlink()
    second = h.run()
    assert second.returncode == 0, second.stderr

    install_dir = h.home / ".local" / "share" / "voice-for-terminal"
    assert (install_dir / "VERSION").read_text(encoding="utf-8").strip() == "2"
    assert config_file.read_text(encoding="utf-8") == custom_content + '\nstart_dictation_shortcut = "super+shift+v"\n'

    calls = h.calls()
    assert not any(c.startswith("tailscale serve --bg") for c in calls)
    assert any("http://127.0.0.1:8777/health" in c for c in calls)
    assert "systemctl --user restart voice-for-terminal.service" in calls
    # The certificate is created once per laptop: a reinstall keeps it, so paired phones stay paired.
    assert tls.load_identity(h.tls_dir) == first_identity
    assert f"https://{first_identity.hostname}:8766" in second.stdout
    assert any(ch in second.stdout for ch in ("▀", "▄", "█"))
    assert "existing-user-secret-token" not in second.stdout
    assert "existing-user-secret-token" not in second.stderr


def test_existing_config_with_empty_token_fails_without_modifying_file(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    config_dir = h.home / ".config" / "voice-for-terminal"
    config_dir.mkdir(parents=True)
    config_file = config_dir / "config.toml"
    original = 'token = ""\nhost = "127.0.0.1"\nport = 8765\n'
    config_file.write_text(original, encoding="utf-8")

    res = h.run()
    assert res.returncode != 0
    assert "token" in res.stderr.lower()
    assert config_file.read_text(encoding="utf-8") == original


TAILSCALE_QUESTION = "Allow this account to manage Tailscale without sudo? [y/N]:"


@pytest.mark.parametrize("piped", [False, True])
def test_tailscale_operator_permission_is_granted_after_a_yes(tmp_path: Path, piped: bool) -> None:
    h = InstallerHarness(tmp_path)
    h.set_tailscale(serve_mode="needs-operator")

    # The first line answers the shortcut question.
    res = h.run_piped_on_terminal("\ny\n") if piped else h.run_with_terminal("\ny\n")
    assert res.returncode == 0, res.stdout + res.stderr

    assert TAILSCALE_QUESTION in res.stdout
    before_question = res.stdout[: res.stdout.index(TAILSCALE_QUESTION)]
    assert "manage Tailscale on this computer without sudo" in before_question
    assert 'take it back with: sudo tailscale set --operator=""' in before_question
    calls = h.calls()
    assert "sudo tailscale set --operator=testuser" in calls
    assert "tailscale set --operator=testuser" in calls
    assert calls.count("tailscale serve --bg http://127.0.0.1:8765") == 2
    assert calls.count("tailscale serve status --json") == 4
    assert "Tailscale is set up too" in res.stdout


@pytest.mark.parametrize("typed", ["\n\n", "\nn\n", "\nwhat\n", None])
@pytest.mark.parametrize("piped", [False, True])
def test_tailscale_operator_permission_is_not_granted_without_a_yes(
    tmp_path: Path, typed: str | None, piped: bool
) -> None:
    h = InstallerHarness(tmp_path)
    h.set_tailscale(serve_mode="needs-operator")

    if typed is None:
        res = h.run(piped=piped)
    else:
        res = h.run_piped_on_terminal(typed) if piped else h.run_with_terminal(typed)

    output = res.stdout + res.stderr
    assert res.returncode == 0, output
    assert (TAILSCALE_QUESTION in output) is (typed is not None)
    assert not any("--operator" in c for c in h.calls())
    assert "run: sudo tailscale set --operator=testuser" in output
    assert "Receiver on this Wi-Fi:" in res.stdout
    assert "Receiver over Tailscale" not in res.stdout
    assert "Tailscale: not set up" in res.stdout
    assert "Tailscale is set up too" not in res.stdout
    assert "/voice for terminal laptop receiver is ready." in res.stdout


def test_tailscale_command_is_printed_when_sudo_fails_after_a_yes(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_tailscale(serve_mode="needs-operator")
    _write_exec(h.bin_dir / "sudo", '#!/usr/bin/env bash\n[[ "$*" == "-n true" ]]\n')

    res = h.run_with_terminal("\ny\n")

    assert res.returncode == 0, res.stderr
    assert "That did not work. Run it yourself: sudo tailscale set --operator=testuser" in res.stderr
    assert "Tailscale is set up too" not in res.stdout


def test_tailscale_that_already_may_serve_asks_nothing(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)

    res = h.run_with_terminal("\n")

    assert res.returncode == 0, res.stderr
    assert TAILSCALE_QUESTION not in res.stdout
    assert not any(c.startswith("sudo ") for c in h.calls())
    assert "Tailscale is set up too" in res.stdout


@pytest.mark.parametrize(
    "handler",
    [
        {"Proxy": "http://127.0.0.1:3000"},
        {"Proxy": "http://127.0.0.1:87650"},
        {"Proxy": "http://127.0.0.1:8777"},
        {"Path": "/srv/other-app"},
        {"Text": "another application"},
    ],
)
@pytest.mark.parametrize("foreground", [False, True])
def test_tailscale_conflicting_root_is_preserved(
    tmp_path: Path, handler: dict, foreground: bool
) -> None:
    h = InstallerHarness(tmp_path)
    config = {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {"test-laptop.example.ts.net:443": {"Handlers": {"/": handler}}},
    }
    if foreground:
        config = {"Foreground": {"session": config}}
    h.set_tailscale(serve_config=config)

    res = h.run(piped=True)

    assert res.returncode == 0, res.stderr
    assert "already" in res.stderr
    assert "tailscale serve --bg --https=443 --set-path=/ http://127.0.0.1:8765" in res.stderr
    assert json.loads(h.serve_config_file.read_text()) == config
    assert not any(c.startswith("tailscale serve --bg") for c in h.calls())
    assert "Tailscale was not set up" in res.stderr
    assert "Tailscale: not set up" in res.stdout
    assert "/voice for terminal laptop receiver is ready." in res.stdout


@pytest.mark.parametrize("mount", ["/health", "/health/", "/dictate", "/dictate/"])
@pytest.mark.parametrize("foreground", [False, True])
def test_pairing_leaves_out_tailscale_when_an_endpoint_is_overridden(
    tmp_path: Path, mount: str, foreground: bool
) -> None:
    h = InstallerHarness(tmp_path)
    config = {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {
            "test-laptop.example.ts.net:443": {
                "Handlers": {
                    "/": {"Proxy": "http://127.0.0.1:8765"},
                    mount: {"Proxy": "http://127.0.0.1:3000"},
                }
            }
        },
    }
    if foreground:
        config = {"Foreground": {"session": config}}
    h.set_tailscale(serve_config=config)

    res = h.run(piped=True)

    assert res.returncode == 0, res.stderr
    assert "Receiver on this Wi-Fi:" in res.stdout
    assert "Receiver over Tailscale" not in res.stdout
    assert "Tailscale: not set up" in res.stdout
    assert "Tailscale is set up too" not in res.stdout
    assert "separate /health or /dictate handlers" in res.stderr
    assert any(ch in res.stdout for ch in ("▀", "▄", "█"))
    assert json.loads(h.serve_config_file.read_text()) == config
    assert not any(c.startswith("tailscale serve --bg") for c in h.calls())


@pytest.mark.parametrize("foreground", [False, True])
def test_tailscale_matching_root_is_left_untouched(tmp_path: Path, foreground: bool) -> None:
    h = InstallerHarness(tmp_path)
    config = {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {
            "test-laptop.example.ts.net:443": {
                "Handlers": {
                    "/": {"Proxy": "http://127.0.0.1:8765"},
                    "/other": {"Proxy": "http://127.0.0.1:3000"},
                }
            }
        },
        "AllowFunnel": {"test-laptop.example.ts.net:443": True},
    }
    if foreground:
        config = {"Foreground": {"session": config}}
    h.set_tailscale(serve_config=config)

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert "Receiver over Tailscale (for use away from this Wi-Fi): https://test-laptop.example.ts.net" in res.stdout
    assert json.loads(h.serve_config_file.read_text()) == config
    assert not any(c.startswith("tailscale serve --bg") for c in h.calls())
    assert h.calls().count("tailscale serve status --json") == 3


def test_tailscale_adds_root_without_changing_other_paths_or_ports(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    config = {
        "TCP": {"443": {"HTTPS": True}, "8443": {"HTTPS": True}},
        "Web": {
            "test-laptop.example.ts.net:443": {
                "Handlers": {"/other": {"Proxy": "http://127.0.0.1:8765"}}
            },
            "test-laptop.example.ts.net:8443": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}
            },
        },
    }
    h.set_tailscale(serve_config=config)

    res = h.run()

    assert res.returncode == 0, res.stderr
    config["Web"]["test-laptop.example.ts.net:443"]["Handlers"]["/"] = {
        "Proxy": "http://127.0.0.1:8765"
    }
    assert json.loads(h.serve_config_file.read_text()) == config
    assert h.calls().count("tailscale serve --bg http://127.0.0.1:8765") == 1


@pytest.mark.parametrize("matching", [False, True])
def test_tailscale_rechecks_root_after_operator_grant(tmp_path: Path, matching: bool) -> None:
    h = InstallerHarness(tmp_path)
    config = {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {
            "test-laptop.example.ts.net:443": {
                "Handlers": {
                    "/": {"Proxy": "http://127.0.0.1:8765" if matching else "http://127.0.0.1:3000"}
                }
            }
        },
    }
    h.set_tailscale(serve_mode="needs-operator", operator_serve_config=config)

    res = h.run_with_terminal("\ny\n")

    assert res.returncode == 0, res.stderr
    assert ("Receiver over Tailscale" in res.stdout) is matching
    assert json.loads(h.serve_config_file.read_text()) == config
    assert h.calls().count("tailscale serve --bg http://127.0.0.1:8765") == 1
    assert h.calls().count("tailscale serve status --json") == (4 if matching else 3)


@pytest.mark.parametrize("mode", ["status-error", "status-invalid"])
def test_tailscale_unreadable_config_prevents_route_changes(tmp_path: Path, mode: str) -> None:
    h = InstallerHarness(tmp_path)
    h.set_tailscale(serve_mode=mode)

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert "serve status" in res.stderr
    assert not any(c.startswith("tailscale serve --bg") for c in h.calls())
    assert "Tailscale was not set up" in res.stderr
    assert "Tailscale: not set up" in res.stdout
    assert "/voice for terminal laptop receiver is ready." in res.stdout


@pytest.mark.parametrize(
    "config",
    [
        {"TCP": {"443": {"HTTP": True}}},
        {"TCP": {"443": {"TCPForward": "127.0.0.1:3000"}}},
        {
            "TCP": {"443": {"HTTPS": True}},
            "Web": {
                "test-laptop.example.ts.net:443": {
                    "Handlers": {"/other": {"Proxy": "http://127.0.0.1:3000"}}
                }
            },
            "AllowFunnel": {"test-laptop.example.ts.net:443": True},
        },
    ],
)
def test_tailscale_preserves_other_port_443_settings(tmp_path: Path, config: dict) -> None:
    h = InstallerHarness(tmp_path)
    h.set_tailscale(serve_config=config)

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert json.loads(h.serve_config_file.read_text()) == config
    assert not any(c.startswith("tailscale serve --bg") for c in h.calls())
    assert "Tailscale was not set up" in res.stderr
    assert "Tailscale: not set up" in res.stdout
    assert "/voice for terminal laptop receiver is ready." in res.stdout


def test_tailscale_operator_permission_noninteractive_without_sudo_prints_fix(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_tailscale(serve_mode="needs-operator")
    h.set_sudo(enabled=True, passwordless=False)

    res = h.run()
    assert res.returncode == 0, res.stderr
    assert "run: sudo tailscale set --operator=testuser" in res.stdout
    assert "Receiver on this Wi-Fi:" in res.stdout
    assert "Tailscale: not set up" in res.stdout


def test_tailscale_https_not_enabled_prints_clear_fix(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_tailscale(serve_mode="https-disabled")

    res = h.run()
    assert res.returncode == 0, res.stderr
    assert "https://login.tailscale.com/admin/dns" in res.stderr
    assert "HTTPS Certificates" in res.stderr
    assert "Tailscale: not set up" in res.stdout


def test_tailscale_serve_exit0_without_route_shows_enable_link_and_pairs_without_tailscale(
    tmp_path: Path,
) -> None:
    h = InstallerHarness(tmp_path)
    h.set_tailscale(serve_mode="enable-link-exit0")

    res = h.run()
    assert res.returncode == 0, res.stderr
    assert ENABLE_SERVE_LINK in res.stderr
    assert "https://login.tailscale.com/admin/dns" in res.stderr
    assert "Receiver on this Wi-Fi:" in res.stdout
    assert "Receiver over Tailscale" not in res.stdout
    assert "Tailscale: not set up" in res.stdout
    assert "Tailscale is set up too" not in res.stdout
    assert any(ch in res.stdout for ch in ("▀", "▄", "█"))
    config_file = h.home / ".config" / "voice-for-terminal" / "config.toml"
    assert f"voice-for-terminal-pair --config {config_file}" in h.calls()


def test_tailscale_serve_enable_link_is_shown_while_tailscale_waits(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_tailscale(serve_mode="enable-link-wait")

    proc = subprocess.Popen(
        ["bash", str(INSTALL_SCRIPT)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=h.env(),
        start_new_session=True,
    )
    assert proc.stderr is not None
    seen_before_enable: list[str] = []
    for line in proc.stderr:
        seen_before_enable.append(line)
        if ENABLE_SERVE_LINK in line:
            # The user follows the link while `tailscale serve` is still waiting.
            h.serve_enabled_flag.touch()
            break
    stdout, rest_stderr = proc.communicate(timeout=30)

    assert any(ENABLE_SERVE_LINK in line for line in seen_before_enable), rest_stderr
    assert proc.returncode == 0, rest_stderr
    assert "Receiver over Tailscale (for use away from this Wi-Fi): https://test-laptop.example.ts.net" in stdout


def test_tailscale_keeps_waiting_when_the_terminal_of_a_nohup_install_closes(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_tailscale(serve_mode="enable-link-wait")

    with subprocess.Popen(
        ["bash", str(INSTALL_SCRIPT)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=h.env(),
        start_new_session=True,
        preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN),  # what nohup does
    ) as proc:
        assert proc.stderr is not None
        for line in proc.stderr:
            if "Waiting for Serve to be enabled" in line:
                break
        os.killpg(proc.pid, signal.SIGHUP)
        h.serve_enabled_flag.touch()
        stdout, stderr = proc.communicate(timeout=30)

    assert proc.returncode == 0, stderr
    assert "Receiver over Tailscale" in stdout


def _script_that_waits_one_second_for_tailscale(tmp_path: Path) -> Path:
    text = INSTALL_SCRIPT.read_text(encoding="utf-8")
    return _write_exec(tmp_path / "install.sh", text.replace("TAILSCALE_SERVE_TIMEOUT=120", "TAILSCALE_SERVE_TIMEOUT=1"))


@pytest.mark.parametrize("wrapper", [False, True])
def test_install_goes_on_without_tailscale_when_nobody_enables_serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrapper: bool
) -> None:
    h = InstallerHarness(tmp_path)
    h.set_tailscale(serve_mode="enable-link-wait")
    if wrapper:  # A script that starts the real program and waits for it.
        (h.bin_dir / "tailscale").rename(h.bin_dir / "tailscale-program")
        _write_exec(h.bin_dir / "tailscale", f'#!/usr/bin/env bash\n"{h.bin_dir}/tailscale-program" "$@"\nexit $?\n')
    monkeypatch.setitem(globals(), "INSTALL_SCRIPT", _script_that_waits_one_second_for_tailscale(tmp_path))

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert ENABLE_SERVE_LINK in res.stderr
    assert "Tailscale was still waiting" in res.stderr
    assert "Receiver on this Wi-Fi:" in res.stdout
    assert "Tailscale: not set up" in res.stdout


def test_install_log_redirected_to_file_keeps_earlier_output(tmp_path: Path) -> None:
    # `curl ... | bash > install.log 2>&1`: the log must keep everything the
    # installer printed before the `tailscale serve` step, not just what follows.
    h = InstallerHarness(tmp_path)
    log_path = tmp_path / "install.log"

    with log_path.open("w", encoding="utf-8") as log:
        res = subprocess.run(
            ["bash", str(INSTALL_SCRIPT)],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=h.env(),
            start_new_session=True,
            timeout=30,
        )

    data = log_path.read_bytes()
    assert res.returncode == 0, data.decode("utf-8", "replace")
    assert b"\0" not in data
    text = data.decode("utf-8")
    config_file = h.home / ".config" / "voice-for-terminal" / "config.toml"
    assert f"Created {config_file} (mode 600)" in text
    assert "Available within your tailnet:" in text
    assert "/voice for terminal laptop receiver is ready." in text


def test_health_check_fails_fast_when_service_crash_loops(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_curl(ok_after=0)
    h.set_systemctl(crash_looping=True)

    res = h.run(extra_env={"VOICE_FOR_TERMINAL_HEALTH_TIMEOUT": "20"})
    assert res.returncode != 0
    assert "crashed before becoming healthy" in res.stderr
    assert "journalctl --user -u voice-for-terminal.service -n 50" in res.stderr
    assert "Timed out" not in res.stderr


def test_health_check_rejects_stale_receiver_answering_while_service_crash_loops(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_curl(ok_after=1)
    h.set_systemctl(crash_looping=True)

    res = h.run(extra_env={"VOICE_FOR_TERMINAL_HEALTH_TIMEOUT": "20"})
    assert res.returncode != 0
    assert "laptop receiver is ready" not in res.stdout
    assert "crashed before becoming healthy" in res.stderr
    assert "stale Receiver" in res.stderr
    assert "journalctl --user -u voice-for-terminal.service -n 50" in res.stderr


def test_install_rejects_stale_receiver_while_restarted_service_is_still_loading(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_curl(stale_receiver=True)

    res = h.run()
    assert res.returncode != 0
    assert "laptop receiver is ready" not in res.stdout
    assert "stale Receiver" in res.stderr
    assert "journalctl --user -u voice-for-terminal.service -n 50" in res.stderr


def test_health_check_fails_fast_when_service_stops_while_health_answers(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_systemctl(stopped=True)

    res = h.run(extra_env={"VOICE_FOR_TERMINAL_HEALTH_TIMEOUT": "20"})
    assert res.returncode != 0
    assert "laptop receiver is ready" not in res.stdout
    assert "stopped or crashed before becoming healthy" in res.stderr
    assert "stale Receiver" in res.stderr
    assert "Timed out" not in res.stderr


@pytest.mark.parametrize(
    ("setup_case", "expected_snippet"),
    [
        ("no-wayland", "Wayland"),
        ("no-paste", "wl-clipboard"),
        ("wl-copy-only", "wtype"),
        ("wtype-only", "wl-copy"),
        ("no-python-or-uv", "Python 3.11+ or uv"),
        ("unsupported-os", "requires Linux or macOS"),
    ],
)
def test_prerequisite_failures_print_clear_fix_and_do_not_install(
    tmp_path: Path,
    setup_case: str,
    expected_snippet: str,
) -> None:
    h = InstallerHarness(tmp_path)
    extra_env: dict[str, str] = {}

    if setup_case == "no-wayland":
        extra_env = {"WAYLAND_DISPLAY": "", "XDG_SESSION_TYPE": "x11"}
    elif setup_case == "no-paste":
        h.set_paste_tool("none")
    elif setup_case == "wl-copy-only":
        h.set_paste_tool("wl-copy-only")
    elif setup_case == "wtype-only":
        h.set_paste_tool("wtype-only")
    elif setup_case == "no-python-or-uv":
        h.set_uv(enabled=False)
        h.set_python3(enabled=True, fake_old_version=True)
    elif setup_case == "unsupported-os":
        h.remove_bin("uname")
        _write_exec(h.bin_dir / "uname", "#!/usr/bin/env bash\necho FreeBSD\n")

    res = h.run(extra_env=extra_env)
    assert res.returncode != 0
    assert expected_snippet in res.stderr
    assert not (h.home / ".local" / "share" / "voice-for-terminal").exists()
    assert not (h.home / ".config" / "voice-for-terminal").exists()


@pytest.mark.parametrize(
    "tailscale_setup",
    [
        pytest.param({"enabled": False}, id="not-installed"),
        pytest.param({"backend_state": "NeedsLogin"}, id="logged-out"),
        pytest.param({"status_rc": 1}, id="daemon-down"),
    ],
)
def test_install_without_tailscale_sets_up_the_local_network_path_only(
    tmp_path: Path, tailscale_setup: dict
) -> None:
    h = InstallerHarness(tmp_path)
    h.set_tailscale(**tailscale_setup)

    res = h.run(piped=True)

    assert res.returncode == 0, res.stderr
    assert not any(c.startswith("tailscale serve") and "status" not in c for c in h.calls())
    identity = tls.load_identity(h.tls_dir)
    assert identity is not None
    assert f"Receiver on this Wi-Fi: https://{identity.hostname}:8766" in res.stdout
    assert "Receiver over Tailscale" not in res.stdout
    assert any(ch in res.stdout for ch in ("▀", "▄", "█"))
    assert "Optional: to dictate away from this Wi-Fi" in res.stdout
    assert "Nothing else to install" in res.stdout
    assert "Tailscale is required" not in res.stdout + res.stderr
    assert "/voice for terminal laptop receiver is ready." in res.stdout


def test_install_prints_no_firewall_text_when_no_firewall_is_active(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert "firewall" not in (res.stdout + res.stderr).lower()


def test_install_explains_an_active_ufw_and_prints_exact_commands_without_a_terminal(
    tmp_path: Path,
) -> None:
    h = InstallerHarness(tmp_path)
    h.set_systemctl(active_services=("ufw",))
    _write_exec(h.bin_dir / "ufw", f'#!/usr/bin/env bash\necho "ufw $*" >> "{h.log_file}"\n')

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert "ufw firewall is active" in res.stdout
    assert "TCP port 8766" in res.stdout
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"):
        assert f"sudo ufw allow from {cidr} to any port 8766 proto tcp" in res.stdout
    assert "To open it yourself, run:" in res.stdout
    # With no terminal to ask on, nothing is changed.
    assert not any(c.startswith(("sudo ufw", "ufw ")) for c in h.calls())
    assert "Receiver on this Wi-Fi:" in res.stdout


@pytest.mark.parametrize("answer", ["y", ""])
def test_piped_install_asks_before_it_opens_the_ufw_port(tmp_path: Path, answer: str) -> None:
    h = InstallerHarness(tmp_path)
    h.set_systemctl(active_services=("ufw",))
    _write_exec(h.bin_dir / "ufw", "#!/usr/bin/env bash\nexit 0\n")

    # The first line answers the shortcut question.
    res = h.run_piped_on_terminal(f"\n{answer}\n")

    assert res.returncode == 0, res.stdout
    assert "Open the port now with sudo? [y/N]" in res.stdout
    opened = [c for c in h.calls() if c.startswith("sudo ufw allow from ")]
    assert len(opened) == (3 if answer == "y" else 0)
    assert ("Port opened for your local network." in res.stdout) is (answer == "y")
    assert ("To open it yourself, run:" in res.stdout) is (answer != "y")


def test_install_says_nothing_about_ufw_that_is_installed_but_off(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_systemctl(active_services=("ufw",))
    h.ufw_conf.write_text("ENABLED=no\n", encoding="utf-8")

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert "firewall" not in (res.stdout + res.stderr).lower()


def test_fresh_install_uv_only_without_system_python3(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_python3(enabled=False)

    res = h.run()
    assert res.returncode == 0, res.stderr
    assert "https://test-laptop.example.ts.net" in res.stdout


def test_health_check_timeout_prints_journalctl_and_pairing_hint(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_curl(ok_after=0)

    res = h.run(extra_env={"VOICE_FOR_TERMINAL_HEALTH_TIMEOUT": "0"})
    assert res.returncode != 0
    assert "Timed out" in res.stderr
    assert "journalctl --user -u voice-for-terminal.service" in res.stderr

    pair_bin = h.home / ".local" / "share" / "voice-for-terminal" / ".venv" / "bin" / "voice-for-terminal-pair"
    assert f"pair your iPhone with: {pair_bin}" in res.stderr
    assert pair_bin.is_file()


def test_wayland_env_hint_restarts_service_after_import(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_systemctl(wayland_in_env=False)

    res = h.run()
    assert res.returncode == 0, res.stderr
    assert (
        "systemctl --user import-environment WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE"
        " && systemctl --user restart voice-for-terminal.service"
    ) in res.stderr


@pytest.mark.parametrize("session_target", [True, False])
def test_says_when_nothing_starts_the_service_at_login(tmp_path: Path, session_target: bool) -> None:
    h = InstallerHarness(tmp_path)
    h.set_systemctl(active_services=("graphical-session.target",) if session_target else ())

    res = h.run()

    assert res.returncode == 0, res.stderr
    warning = "nothing starts the Receiver at your next login unless your desktop's autostart already does"
    assert (warning in res.stderr) is not session_target


def test_the_service_gets_the_model_folder_and_until_logout_the_proxy(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    unit = h.home / ".config" / "systemd" / "user" / "voice-for-terminal.service"
    shipped = (REPO_ROOT / "laptop" / "systemd" / unit.name).read_text(encoding="utf-8")
    runtime = tmp_path / "runtime"
    proxy = runtime / "systemd" / "user" / f"{unit.name}.d" / "voice-for-terminal-proxy.conf"
    settings = {"XDG_RUNTIME_DIR": str(runtime)}

    res = h.run(extra_env={**settings, "HF_HOME": '/models/my "50%"', "https_proxy": "http://me:a%40b@192.0.2.10:3128",
                           "all_proxy": "socks5://192.0.2.10:1080"})

    assert res.returncode == 0, res.stderr
    assert unit.read_text(encoding="utf-8") == (
        shipped + '\n[Service]\nEnvironment="HF_HOME=/models/my \\"50%%\\""\n'
    )
    assert proxy.read_text(encoding="utf-8") == (
        '[Service]\nEnvironment="https_proxy=http://me:a%%40b@192.0.2.10:3128"\n'
    )
    assert stat.S_IMODE(proxy.stat().st_mode) == 0o600
    assert "a%40b" not in res.stdout + res.stderr

    assert h.run(extra_env=settings).returncode == 0
    assert unit.read_text(encoding="utf-8") == shipped
    assert not proxy.exists()


def test_upgrade_fails_cleanly_on_non_fast_forward_checkout(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    assert h.run().returncode == 0

    install_dir = h.home / ".local" / "share" / "voice-for-terminal"
    config_file = h.home / ".config" / "voice-for-terminal" / "config.toml"
    saved_config = config_file.read_text(encoding="utf-8")

    # Create a divergent local commit so git pull --ff-only fails.
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    (install_dir / "LOCAL_CHANGE").write_text("local\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(install_dir), "add", "LOCAL_CHANGE"], check=True, env=git_env)
    subprocess.run(
        ["git", "-C", str(install_dir), "commit", "-m", "local"],
        check=True,
        env=git_env,
        capture_output=True,
    )
    (h.origin / "VERSION").write_text("2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(h.origin), "add", "VERSION"], check=True, env=git_env)
    subprocess.run(
        ["git", "-C", str(h.origin), "commit", "-m", "upstream"],
        check=True,
        env=git_env,
        capture_output=True,
    )

    res = h.run()
    assert res.returncode != 0
    assert "fast-forward" in res.stderr
    assert config_file.read_text(encoding="utf-8") == saved_config


def _head(checkout: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def _changes(checkout: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(checkout), "status", "--porcelain"], check=True, capture_output=True, text=True
    ).stdout


def test_update_after_a_killed_one_still_knows_the_version_from_before(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    assert h.run().returncode == 0
    install_dir = h.home / ".local" / "share" / "voice-for-terminal"
    (install_dir / ".venv" / "old-package").touch()
    (h.origin / "VERSION").write_text("2\n", encoding="utf-8")
    h.commit_to_origin("v2")
    h.package_step.write_text("kill", encoding="utf-8")
    assert h.run().returncode != 0
    h.package_step.write_text("fail", encoding="utf-8")

    res = h.run()

    assert res.returncode != 0
    assert (install_dir / "VERSION").read_text(encoding="utf-8") == "1\n"
    assert (install_dir / ".venv" / "old-package").exists()
    h.package_step.unlink()
    assert h.run().returncode == 0
    assert (install_dir / "VERSION").read_text(encoding="utf-8") == "2\n"


@pytest.mark.parametrize("git_writes_files", [False, True])
def test_install_after_a_first_one_killed_while_git_downloads(tmp_path: Path, git_writes_files: bool) -> None:
    h = InstallerHarness(tmp_path)
    kill = _write_exec(h.state_dir / "kill", "#!/usr/bin/env bash\nkill -KILL 0\n")
    # Git runs the first one before it has a version, and the second one for each file it writes.
    settings = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.sshCommand", "GIT_CONFIG_VALUE_0": str(kill),
                "VOICE_FOR_TERMINAL_REPO_URL": "ssh://example-host/repo"}
    if git_writes_files:
        (h.origin / ".gitattributes").write_text("VERSION filter=slow\n", encoding="utf-8")
        h.commit_to_origin("attributes")
        settings = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "filter.slow.smudge", "GIT_CONFIG_VALUE_0": str(kill)}
    assert h.run(extra_env=settings).returncode == -signal.SIGKILL
    install_dir = h.home / ".local" / "share" / "voice-for-terminal"
    assert list(install_dir.parent.iterdir()) != []

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert (install_dir / "VERSION").read_text(encoding="utf-8") == "1\n"
    assert list(install_dir.parent.iterdir()) == [install_dir]


def test_uv_may_download_python_when_the_system_settings_forbid_it(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    uv = h.bin_dir / "uv"
    uv.write_text(uv.read_text(encoding="utf-8").replace(
        "  venv)\n", '  venv)\n    [[ "${UV_PYTHON_DOWNLOADS:-manual}" == automatic ]] || exit 2\n', 1), encoding="utf-8")

    res = h.run()

    assert res.returncode == 0, res.stderr


def test_without_uv_failed_packages_name_the_python_and_the_way_out(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_uv(enabled=False)
    h.package_step.write_text("fail", encoding="utf-8")

    res = h.run()

    assert res.returncode != 0
    # Pip writes "No matching distribution found" or "no matching distributions available".
    assert 'If pip says "no matching distribution" above' in res.stderr
    assert f"not ready for this computer's Python {sys.version.split()[0]} yet: install uv" in res.stderr


def test_update_interrupted_while_git_writes_files_leaves_no_mix(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    (h.origin / ".gitattributes").write_text("VERSION filter=slow\n", encoding="utf-8")
    h.commit_to_origin("attributes")
    assert h.run().returncode == 0
    install_dir = h.home / ".local" / "share" / "voice-for-terminal"
    # Ctrl+C reaches the processes in the installer's own group while git writes the new files.
    slow = _write_exec(
        h.state_dir / "slow",
        f'#!/usr/bin/env bash\nkill -INT -- "-$(cat "{h.state_dir}/group")"\nsleep 1\ncat\n',
    )
    subprocess.run(["git", "-C", str(install_dir), "config", "filter.slow.smudge", str(slow)], check=True)
    early_check = (h.bin_dir / "systemctl").read_text(encoding="utf-8")
    # The installer is its group's leader and the parent of this early check.
    _write_exec(
        h.bin_dir / "systemctl",
        early_check.replace("#!/usr/bin/env bash\n", f'#!/usr/bin/env bash\necho "$PPID" > "{h.state_dir}/group"\n', 1),
    )
    for name in "abc":
        (h.origin / name).write_text("new\n", encoding="utf-8")
    (h.origin / "VERSION").write_text("2\n", encoding="utf-8")
    h.commit_to_origin("v2")

    h.run()

    assert _changes(install_dir) == "?? .venv/\n"


def test_update_with_autostash_does_not_mix_in_conflicting_changes(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    assert h.run().returncode == 0
    install_dir = h.home / ".local" / "share" / "voice-for-terminal"
    subprocess.run(["git", "-C", str(install_dir), "config", "merge.autoStash", "true"], check=True)
    (install_dir / "VERSION").write_text("mine\n", encoding="utf-8")
    (h.origin / "VERSION").write_text("2\n", encoding="utf-8")
    h.commit_to_origin("v2")

    res = h.run()

    assert res.returncode != 0
    assert "Could not fast-forward" in res.stderr
    assert (install_dir / "VERSION").read_text(encoding="utf-8") == "mine\n"


@pytest.mark.parametrize("uv", [True, False])
@pytest.mark.parametrize("ending", ["fail", "interrupt"])
def test_update_that_stops_before_its_packages_are_in_puts_the_old_version_back(
    tmp_path: Path, uv: bool, ending: str
) -> None:
    h = InstallerHarness(tmp_path)
    h.set_uv(enabled=uv)
    assert h.run().returncode == 0
    install_dir = h.home / ".local" / "share" / "voice-for-terminal"
    old_commit = _head(install_dir)
    # What the user changed in the checkout stays: an edit, a staged file and a file of their own.
    example = install_dir / "laptop" / "config.example.toml"
    example.write_text(example.read_text(encoding="utf-8") + "# my note\n", encoding="utf-8")
    (install_dir / "staged.txt").write_text("mine\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(install_dir), "add", "staged.txt"], check=True)
    (install_dir / "own.txt").write_text("mine\n", encoding="utf-8")
    changes = _changes(install_dir)
    (install_dir / ".venv" / "old-package").touch()
    (h.origin / "VERSION").write_text("2\n", encoding="utf-8")
    (h.origin / "laptop" / "new_module.py").write_text("import something_new\n", encoding="utf-8")
    h.commit_to_origin("v2")
    h.package_step.write_text(ending, encoding="utf-8")
    h.log_file.unlink()

    res = h.run()

    assert res.returncode != 0
    assert (install_dir / "VERSION").read_text(encoding="utf-8") == "1\n"
    assert not (install_dir / "laptop" / "new_module.py").exists()
    assert _head(install_dir) == old_commit
    assert example.read_text(encoding="utf-8").endswith("# my note\n")
    assert (install_dir / "staged.txt").read_text(encoding="utf-8") == "mine\n"
    assert (install_dir / "own.txt").read_text(encoding="utf-8") == "mine\n"
    assert _changes(install_dir) == changes
    assert (install_dir / ".venv" / "old-package").exists()
    assert not (install_dir / ".previous-version").exists()
    assert "The update did not finish, so the version from before was put back." in res.stderr
    # The Receiver that still runs is left alone.
    assert not any("stop voice-for-terminal.service" in c for c in h.calls())

    h.package_step.unlink()
    again = h.run()
    assert again.returncode == 0, again.stderr
    assert (install_dir / "VERSION").read_text(encoding="utf-8") == "2\n"
    assert "was put back" not in again.stderr


def test_failed_run_without_a_newer_version_does_not_mention_an_old_one(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    assert h.run().returncode == 0
    h.package_step.write_text("fail", encoding="utf-8")

    res = h.run()

    assert res.returncode != 0
    assert "was put back" not in res.stderr


def _venv(h: InstallerHarness) -> Path:
    return h.home / ".local" / "share" / "voice-for-terminal" / ".venv"


def _drop_receiver_dependency(h: InstallerHarness, name: str = "tornado", version: str = "6.6.2") -> None:
    packages = _venv(h) / "packages"
    metadata = packages / f"{name}-{version}.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text(f"Name: {name}\nVersion: {version}\n", encoding="utf-8")
    (packages / "sitecustomize.py").write_text(f"import sys\nsys.modules[{name!r}] = None\n", encoding="utf-8")
    python = _venv(h) / "bin" / "python"
    python.rename(python.with_name("python-with-packages"))
    _write_exec(
        python,
        f'''#!/usr/bin/env bash
if [[ "${{1:-}}" == "-m" && "${{2:-}}" == "pip" ]]; then
  exec "$0-with-packages" "$@"
fi
PYTHONPATH="{packages}:{REPO_ROOT / 'laptop'}" exec "{sys.executable}" "$@"
''',
    )
    (_venv(h) / "old-environment").touch()


def _keep_receiver_dependency_unavailable(h: InstallerHarness) -> None:
    with (h.python_dir / "sitecustomize.py").open("a", encoding="utf-8") as custom:
        custom.write(
            "original_import = builtins.__import__\n"
            "def import_without_tornado(name, *args, **kwargs):\n"
            "    if name == 'tornado' or name.startswith('tornado.'):\n"
            "        raise ModuleNotFoundError(\"No module named 'tornado'\")\n"
            "    return original_import(name, *args, **kwargs)\n"
            "builtins.__import__ = import_without_tornado\n"
        )


@pytest.mark.parametrize("uv", [True, False])
@pytest.mark.parametrize("available", [True, False])
def test_receiver_dependencies_are_usable_after_environment_repair(
    tmp_path: Path, uv: bool, available: bool
) -> None:
    h = InstallerHarness(tmp_path)
    h.set_uv(enabled=uv)
    assert h.run().returncode == 0
    _drop_receiver_dependency(h)
    python = _venv(h) / "bin" / "python"
    metadata = subprocess.run(
        [str(python), "-c", "from importlib.metadata import version; print(version('tornado'))"],
        capture_output=True, text=True, check=True,
    )
    assert metadata.stdout.strip() == "6.6.2"
    assert subprocess.run([str(python), "-c", "import tornado.httpserver"], capture_output=True).returncode != 0
    if not available:
        _keep_receiver_dependency_unavailable(h)
    (h.origin / "VERSION").write_text("2\n", encoding="utf-8")
    h.commit_to_origin("Receiver version")
    h.log_file.unlink()

    res = h.run()

    assert (res.returncode == 0) is available, res.stderr
    assert (_venv(h) / "old-environment").exists() is (not available)
    assert not (_venv(h) / ".venv").exists()
    assert not (_venv(h).parent / ".previous-version").exists()
    assert (_venv(h).parent / "VERSION").read_text(encoding="utf-8") == ("2\n" if available else "1\n")
    creations = [c for c in h.calls() if c.startswith(("uv venv ", "python3 -m venv "))]
    assert len(creations) == 1
    if available:
        assert subprocess.run([str(python), "-c", "import voice_for_terminal.server"], capture_output=True).returncode == 0
    else:
        assert "could not be loaded in the new Python environment" in res.stderr
        assert not any(c.startswith("systemctl --user restart ") for c in h.calls())


@pytest.mark.parametrize("uv", [True, False])
@pytest.mark.parametrize(("ending", "creations"), [("fail-old", 1), ("fail", 1), ("caught-interrupt", 0)])
def test_failed_package_install_makes_the_environment_anew_once(
    tmp_path: Path, uv: bool, ending: str, creations: int
) -> None:
    h = InstallerHarness(tmp_path)
    h.set_uv(enabled=uv)
    assert h.run().returncode == 0
    (_venv(h) / "old-environment").touch()
    (h.origin / "VERSION").write_text("2\n", encoding="utf-8")
    h.commit_to_origin("v2")
    h.package_step.write_text(ending, encoding="utf-8")
    h.log_file.unlink()

    res = h.run()

    repaired = ending == "fail-old"
    assert (res.returncode == 0) is repaired, res.stderr
    assert (_venv(h) / "old-environment").exists() is (not repaired)
    assert (_venv(h).parent / "VERSION").read_text(encoding="utf-8") == ("2\n" if repaired else "1\n")
    assert not (_venv(h).parent / ".previous-version").exists()
    assert len([c for c in h.calls() if c.startswith(("uv venv ", "python3 -m venv "))]) == creations
    assert ("Could not install the Receiver's packages." in res.stderr) is (ending == "fail")


def test_pairing_dependency_is_usable_after_environment_repair(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    assert h.run().returncode == 0
    _drop_receiver_dependency(h, "segno", "1.6.6")
    python = _venv(h) / "bin" / "python"
    metadata = subprocess.run(
        [str(python), "-c", "from importlib.metadata import version; print(version('segno'))"],
        capture_output=True, text=True, check=True,
    )
    assert metadata.stdout.strip() == "1.6.6"
    assert subprocess.run([str(python), "-c", "import voice_for_terminal.server"], capture_output=True).returncode == 0
    assert subprocess.run([str(python), "-c", "import segno"], capture_output=True).returncode != 0
    h.log_file.unlink()

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert not (_venv(h) / "old-environment").exists()
    assert len([c for c in h.calls() if c.startswith("uv venv ")]) == 1
    assert subprocess.run([str(python), "-c", "import voice_for_terminal.pair"], capture_output=True).returncode == 0


@pytest.mark.parametrize("uv", [True, False])
def test_first_install_checks_dependencies_once(tmp_path: Path, uv: bool) -> None:
    h = InstallerHarness(tmp_path)
    h.set_uv(enabled=uv)
    _keep_receiver_dependency_unavailable(h)

    res = h.run()

    assert res.returncode != 0
    assert "could not be loaded in the new Python environment" in res.stderr
    assert "was put back" not in res.stderr
    assert len([c for c in h.calls() if c.startswith(("uv venv ", "python3 -m venv "))]) == 1


def test_ordinary_package_install_keeps_a_usable_environment(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    assert h.run().returncode == 0
    _drop_receiver_dependency(h)
    uv = h.bin_dir / "uv"
    uv.rename(h.bin_dir / "uv-install")
    python = _venv(h) / "bin" / "python"
    _write_exec(
        uv,
        f'''#!/usr/bin/env bash
"{h.bin_dir / 'uv-install'}" "$@" || exit
if [[ "$1" == pip ]]; then
  cp "{python.with_name('python-with-packages')}" "{python}"
fi
''',
    )
    h.log_file.unlink()

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert (_venv(h) / "old-environment").exists()
    assert not any(c.startswith("uv venv ") for c in h.calls())


PYTHON_WITHOUT_PIP = f"""#!/usr/bin/env bash
if [[ "${{1:-}}" == "-m" && "${{2:-}}" == "pip" ]]; then
  echo "$0: No module named pip" >&2
  exit 1
fi
PYTHONPATH="{REPO_ROOT / 'laptop'}" exec "{sys.executable}" "$@"
"""


def _drop_pip(h: InstallerHarness) -> None:
    """Leave a virtualenv whose Python runs, but which has no pip."""
    _write_exec(_venv(h) / "bin" / "python", PYTHON_WITHOUT_PIP)
    (_venv(h) / "old-environment").touch()


def test_install_works_once_the_missing_venv_package_is_there(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_uv(enabled=False)
    working_python3 = (h.bin_dir / "python3").read_text(encoding="utf-8")
    # Debian and Ubuntu without python3-venv: the command fails and leaves a virtualenv without pip.
    template = _write_exec(h.state_dir / "python-without-pip", PYTHON_WITHOUT_PIP)
    _write_exec(
        h.bin_dir / "python3",
        f"""#!/usr/bin/env bash
if [[ "${{1:-}}" == "-m" ]]; then
  mkdir -p "$3/bin"
  cp "{template}" "$3/bin/python"
  echo "The virtual environment was not created successfully because ensurepip is not available." >&2
  exit 1
fi
exec "{sys.executable}" "$@"
""",
    )
    first = h.run()
    assert first.returncode != 0
    assert "python3-venv" in first.stderr
    _write_exec(h.bin_dir / "python3", working_python3)

    second = h.run()

    assert second.returncode == 0, second.stderr


def test_rerun_replaces_a_virtualenv_without_pip_when_there_is_no_uv(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    h.set_uv(enabled=False)
    assert h.run().returncode == 0
    _drop_pip(h)

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert not (_venv(h) / "old-environment").exists()
    assert not (_venv(h).parent / ".previous-version").exists()


def test_rerun_with_uv_keeps_a_virtualenv_without_pip(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    assert h.run().returncode == 0
    _drop_pip(h)

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert (_venv(h) / "old-environment").exists()


@pytest.mark.parametrize("uv", [True, False])
def test_rerun_replaces_a_virtualenv_whose_python_is_gone(tmp_path: Path, uv: bool) -> None:
    h = InstallerHarness(tmp_path)
    h.set_uv(enabled=uv)
    assert h.run().returncode == 0
    python = _venv(h) / "bin" / "python"
    python.unlink()
    python.symlink_to(tmp_path / "removed-python")
    (_venv(h) / "old-environment").touch()

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert not (_venv(h) / "old-environment").exists()


@pytest.mark.parametrize("ending", ["fail", "interrupt"])
def test_replaced_virtualenv_comes_back_when_the_new_one_gets_no_packages(tmp_path: Path, ending: str) -> None:
    h = InstallerHarness(tmp_path)
    h.set_uv(enabled=False)
    assert h.run().returncode == 0
    # A virtualenv that uv made has no pip but still runs the Receiver, so it must not get lost.
    _drop_pip(h)
    h.package_step.write_text(ending, encoding="utf-8")

    res = h.run()

    assert res.returncode != 0
    assert (_venv(h) / "old-environment").exists()
    assert not (_venv(h).parent / ".previous-version").exists()


def _project_folder(h: InstallerHarness) -> Path:
    """A folder with Python and uv files of its own, and an uv that reads its settings there."""
    project = h.tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[tool.uv.pip]\nindex-url = "https://example.invalid"\n', encoding="utf-8")
    for folder in (project, h.home):
        for module in ("secrets.py", "json.py"):
            (folder / module).write_text('raise SystemExit("used a file of this folder")\n', encoding="utf-8")
    uv = h.bin_dir / "uv"
    if uv.exists():
        uv.rename(h.bin_dir / "uv-without-settings")
        _write_exec(
            uv,
            f"""#!/usr/bin/env bash
if [[ -e pyproject.toml ]]; then
  echo "error: used the uv settings of $PWD" >&2
  exit 2
fi
exec "{h.bin_dir / 'uv-without-settings'}" "$@"
""",
        )
    return project


@pytest.mark.parametrize("uv", [True, False])
def test_install_works_the_same_from_any_folder(tmp_path: Path, uv: bool) -> None:
    h = InstallerHarness(tmp_path)
    h.set_uv(enabled=uv)
    project = _project_folder(h)

    for _ in ("install", "upgrade"):
        res = h.run(cwd=project)
        assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("name", ["../origin-repo", "origin-link", "bare"])
def test_relative_repository_path_is_read_from_the_folder_the_installer_starts_in(tmp_path: Path, name: str) -> None:
    h = InstallerHarness(tmp_path)
    project = _project_folder(h)
    (project / "origin-link").symlink_to(h.origin)
    subprocess.run(
        ["git", "clone", "--bare", str(h.origin), str(project / "bare.git")], check=True, capture_output=True
    )

    res = h.run(cwd=project, extra_env={"VOICE_FOR_TERMINAL_REPO_URL": name})

    assert res.returncode == 0, res.stderr
    assert (h.home / ".local" / "share" / "voice-for-terminal" / "VERSION").is_file()


def test_relative_home_is_read_from_the_folder_the_installer_starts_in(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)

    res = h.run(cwd=tmp_path, extra_env={"HOME": "home"})

    assert res.returncode == 0, res.stderr
    assert (h.home / ".config" / "voice-for-terminal" / "config.toml").is_file()
    assert not (h.home / "home").exists()


def test_relative_package_folder_is_read_from_the_folder_the_installer_starts_in(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    (tmp_path / "wheels").mkdir()
    seen = h.state_dir / "seen-wheels"
    uv = h.bin_dir / "uv"
    uv.write_text(
        uv.read_text(encoding="utf-8").replace("set -euo pipefail\n", f'printf "%s" "$UV_FIND_LINKS" > "{seen}"\n', 1),
        encoding="utf-8",
    )

    res = h.run(cwd=tmp_path, extra_env={"UV_FIND_LINKS": "wheels"})

    assert res.returncode == 0, res.stderr
    assert seen.read_text(encoding="utf-8") == str(tmp_path / "wheels")


@pytest.mark.parametrize(
    ("name", "separator", "uv"),
    [("UV_FIND_LINKS", ",", True), ("PIP_FIND_LINKS", " ", False),
     ("SSL_CERT_DIR", ":", True), ("SSL_CERT_DIR", ":", False)],
)
def test_relative_path_lists_keep_the_callers_folders(
    tmp_path: Path, name: str, separator: str, uv: bool
) -> None:
    h = InstallerHarness(tmp_path)
    h.set_uv(enabled=uv)
    relative = ["first-folder", "second-folder"]
    if name != "PIP_FIND_LINKS":
        relative[0] = "first folder"
    absolute = tmp_path / "absolute-folder"
    for path in [*(tmp_path / entry for entry in relative), absolute]:
        path.mkdir()
    entries = [*relative, str(absolute)]
    expected = [*(str(tmp_path / entry) for entry in relative), str(absolute)]
    if name == "SSL_CERT_DIR":
        entries = ["", *entries, ""]
        expected = ["", *expected, ""]
    else:
        entries.append("https://example.invalid/wheels")
        expected.append("https://example.invalid/wheels")
    value = separator.join(entries)
    if name == "PIP_FIND_LINKS":
        value = "\t".join(entries[:2]) + "\n" + " ".join(entries[2:])
    seen = h.state_dir / "path-list"
    command = h.bin_dir / ("uv" if uv else "python3")
    base = command.with_name(command.name + "-install")
    command.rename(base)
    _write_exec(
        command,
        f'''#!/usr/bin/env bash
printf '%s' "${{{name}}}" > "{seen}"
exec "{base}" "$@"
''',
    )

    res = h.run(cwd=tmp_path, extra_env={name: value})

    assert res.returncode == 0, res.stderr
    result = seen.read_text(encoding="utf-8")
    assert (result.split() if name == "PIP_FIND_LINKS" else result.split(separator)) == expected


def test_relative_model_cache_is_read_from_the_folder_the_installer_starts_in(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    models = tmp_path / "models"
    models.mkdir()
    seen = h.state_dir / "seen-model-cache"
    uv = h.bin_dir / "uv"
    uv.write_text(
        uv.read_text(encoding="utf-8").replace(
            f'echo "{SPEED_ESTIMATE}"', f'printf "%s" "$HF_HOME" > "{seen}"\necho "{SPEED_ESTIMATE}"'
        ),
        encoding="utf-8",
    )

    res = h.run(cwd=tmp_path, extra_env={"HF_HOME": "models"})

    assert res.returncode == 0, res.stderr
    assert seen.read_text(encoding="utf-8") == str(models)


@pytest.mark.parametrize("proxy_variable", [None, "http_proxy", "all_proxy"])
def test_real_curl_against_local_health_endpoint(tmp_path: Path, proxy_variable: str | None) -> None:
    h = InstallerHarness(tmp_path)

    class _HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/health" and h.service_started_flag.exists():
                body = b'{"ok": true}'
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(HTTPStatus.NOT_FOUND)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _HealthHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        h.set_curl(use_real=True)
        config_dir = h.home / ".config" / "voice-for-terminal"
        config_dir.mkdir(parents=True)
        (config_dir / "config.toml").write_text(
            f'token = "real-curl-test-token"\nhost = "127.0.0.1"\nport = {port}\n',
            encoding="utf-8",
        )

        # Nothing listens on port 9, so a request that goes to the proxy fails.
        res = h.run(extra_env={proxy_variable: "http://127.0.0.1:9"} if proxy_variable else None)
        assert res.returncode == 0, res.stderr
        assert "Receiver on this Wi-Fi: https://vft-" in res.stdout
        assert any(ch in res.stdout for ch in ("▀", "▄", "█"))
        assert "real-curl-test-token" not in res.stdout
    finally:
        server.shutdown()
        server.server_close()


# --- Start-Dictation shortcut -------------------------------------------------------------

NOTIFY = "~/.local/share/voice-for-terminal/.venv/bin/voice-for-terminal-notify"
MANUAL_HINT = "in your compositor config to this command:"
BEGIN = ">>> voice-for-terminal Start-Dictation shortcut (managed by install.sh) >>>"
needs_file_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root can write read-only files")


def _config_file(h: InstallerHarness) -> Path:
    return h.home / ".config" / "voice-for-terminal" / "config.toml"


def _manual_command(h: InstallerHarness) -> str:
    return f"{h.home}/.local/share/voice-for-terminal/.venv/bin/voice-for-terminal-notify"


def _shortcut(h: InstallerHarness) -> str:
    return load_config(_config_file(h)).start_dictation_shortcut


def _hypr_file(h: InstallerHarness, name: str, content: str) -> Path:
    path = h.home / ".config" / "hypr" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _set_hyprctl(h: InstallerHarness, layout: str, variant: str = "") -> None:
    devices = {
        "keyboards": [
            {"name": "power-button", "layout": "de", "variant": "", "main": False},
            {"name": "keyboard", "layout": layout, "variant": variant, "main": True},
        ]
    }
    _write_exec(h.bin_dir / "hyprctl", f"#!/usr/bin/env bash\nprintf '%s' '{json.dumps(devices)}'\n")


def _set_localectl(h: InstallerHarness, layout: str, variant: str = "") -> None:
    variant_line = f"      X11 Variant: {variant}\\n" if variant else ""
    _write_exec(
        h.bin_dir / "localectl",
        f"#!/usr/bin/env bash\nprintf '   System Locale: LANG=C\\n       X11 Layout: {layout}\\n{variant_line}'\n",
    )


def test_noninteractive_install_saves_the_default_shortcut_and_edits_no_compositor_config(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    original = "monitor = , preferred, auto, 1\n"
    conf = _hypr_file(h, "hyprland.conf", original)

    res = h.run(piped=True)

    assert res.returncode == 0, res.stderr
    assert _shortcut(h) == "super+shift+v"
    assert conf.read_text(encoding="utf-8") == original
    assert MANUAL_HINT in res.stdout
    assert "bind Super+Shift+V in your" in res.stdout
    assert _manual_command(h) in res.stdout
    assert "ntfy_topic_url" in res.stderr


def test_interactive_install_shows_the_layout_and_adds_the_chosen_keybind(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    _set_hyprctl(h, "tr,us", "f,")
    original = "bind = SUPER, Q, killactive\n"
    conf = _hypr_file(h, "hyprland.conf", original)

    res = h.run_with_terminal("3\ny\n")

    assert res.returncode == 0, res.stderr
    assert "Keyboard layout: tr f." in res.stdout
    menu = [line for line in res.stdout.splitlines() if line.lstrip()[:2] in {f"{n})" for n in range(1, 7)}]
    assert len(menu) == 5
    assert "Super+Shift+V" in menu[0] and "(default)" in menu[0]
    assert "s) Skip" in res.stdout
    assert _shortcut(h) == "super+shift+j"
    assert conf.read_text(encoding="utf-8") == (
        f"{original}# {BEGIN}\nbind = SUPER SHIFT, J, exec, {NOTIFY}\n"
        "# <<< voice-for-terminal Start-Dictation shortcut <<<\n"
    )


def test_omarchy_gets_a_lua_keybind_with_the_default(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    original = 'o.bind("SUPER + SHIFT + R", "SSH", "ssh")'  # no trailing newline
    lua = _hypr_file(h, "bindings.lua", original)
    conf = _hypr_file(h, "hyprland.conf", "source = x\n")

    res = h.run_with_terminal("\n\n")

    assert res.returncode == 0, res.stderr
    assert _shortcut(h) == "super+shift+v"
    assert lua.read_text(encoding="utf-8") == (
        f'{original}\n-- {BEGIN}\no.bind("SUPER + SHIFT + V", "/voice for terminal nudge", "{NOTIFY}")\n'
        "-- <<< voice-for-terminal Start-Dictation shortcut <<<\n"
    )
    assert conf.read_text(encoding="utf-8") == "source = x\n"


def test_hyprland_with_a_lua_config_gets_manual_instructions_not_a_dead_keybind(tmp_path: Path) -> None:
    # Hyprland 0.57 loads hyprland.lua and ignores a leftover hyprland.conf.
    h = InstallerHarness(tmp_path)
    conf = _hypr_file(h, "hyprland.conf", "source = x\n")
    lua = _hypr_file(h, "hyprland.lua", "-- mine\n")

    res = h.run_with_terminal("\ny\n")

    assert res.returncode == 0, res.stderr
    assert _shortcut(h) == "super+shift+v"
    assert conf.read_text(encoding="utf-8") == "source = x\n"
    assert lua.read_text(encoding="utf-8") == "-- mine\n"
    assert "Add the keybind" not in res.stdout
    assert "bind Super+Shift+V in your" in res.stdout
    assert _manual_command(h) in res.stdout


@pytest.mark.parametrize(("typed", "saved"), [("s\n", ""), ("2\nn\n", "super+alt+v")])
def test_skip_or_declining_leaves_the_compositor_config_alone(tmp_path: Path, typed: str, saved: str) -> None:
    h = InstallerHarness(tmp_path)
    conf = _hypr_file(h, "hyprland.conf", "source = x\n")

    res = h.run_with_terminal(typed)

    assert res.returncode == 0, res.stderr
    assert _shortcut(h) == saved
    assert conf.read_text(encoding="utf-8") == "source = x\n"
    assert (MANUAL_HINT in res.stdout) == bool(saved)


def test_upgrade_keeps_the_saved_choice_and_replaces_the_managed_keybind_in_place(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    conf = _hypr_file(h, "hyprland.conf", "before = 1\n")
    assert h.run_with_terminal("\ny\n").returncode == 0
    conf.write_text(conf.read_text(encoding="utf-8") + "after = 2\n", encoding="utf-8")
    installed = conf.read_text(encoding="utf-8")
    config = _config_file(h)
    config.write_text(config.read_text(encoding="utf-8").replace("super+shift+v", "super+ctrl+alt+m"), encoding="utf-8")
    edited = config.read_text(encoding="utf-8")

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert "keeping the choice saved" in res.stdout
    assert config.read_text(encoding="utf-8") == edited
    assert conf.read_text(encoding="utf-8") == installed.replace(
        "bind = SUPER SHIFT, V,", "bind = SUPER CTRL ALT, M,"
    )


@pytest.mark.parametrize("existing", ["", "super+alt+v"])
def test_upgrade_never_asks_again_for_a_saved_choice(tmp_path: Path, existing: str) -> None:
    h = InstallerHarness(tmp_path)
    assert h.run().returncode == 0
    config = _config_file(h)
    config.write_text(config.read_text(encoding="utf-8").replace("super+shift+v", existing), encoding="utf-8")

    res = h.run_with_terminal("")

    assert res.returncode == 0, res.stderr
    assert _shortcut(h) == existing
    assert "Skip - no shortcut" not in res.stdout


def test_a_keybind_the_user_wrote_is_not_duplicated(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    original = f"bind = SUPER SHIFT, V, exec, {NOTIFY}\n"
    conf = _hypr_file(h, "hyprland.conf", original)

    res = h.run_with_terminal("\n")

    assert res.returncode == 0, res.stderr
    assert conf.read_text(encoding="utf-8") == original
    assert "from a binding of your own" in res.stdout


@pytest.mark.parametrize(
    ("hyprland", "localectl", "xkb", "key"),
    [
        ("us", "ru", "ru", "V"),
        ("ru,us", None, None, "code:55"),
        (None, "gr", "us", "V"),
        (None, "us", "ru", "code:55"),
        (None, "gr", None, "code:55"),
        (None, "(unset)", "il", "code:55"),
        (None, None, "de", "V"),
        (None, None, None, "V"),
    ],
)
def test_keybind_follows_the_detected_layout(
    tmp_path: Path, hyprland: str | None, localectl: str | None, xkb: str | None, key: str
) -> None:
    h = InstallerHarness(tmp_path)
    if hyprland:
        _set_hyprctl(h, hyprland)
    if localectl:
        _set_localectl(h, localectl)
    conf = _hypr_file(h, "hyprland.conf", "")
    env = {"XKB_DEFAULT_LAYOUT": xkb} if xkb else {}
    assert h.run(extra_env=env).returncode == 0
    conf.write_text(f"# {BEGIN}\nold\n# <<< voice-for-terminal Start-Dictation shortcut <<<\n", encoding="utf-8")

    res = h.run(extra_env=env)

    assert res.returncode == 0, res.stderr
    assert f"bind = SUPER SHIFT, {key}, exec, {NOTIFY}\n" in conf.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("xkb_variant", "expected_layout", "expected_shortcut"),
    [
        ("", "ru", "Super+Shift+V (keycode 55 on your layout)"),
        ("latin", "ru latin", "Super+Shift+V"),
    ],
)
def test_session_xkb_overrides_localectl_for_displayed_layout_and_binding(
    tmp_path: Path, xkb_variant: str, expected_layout: str, expected_shortcut: str
) -> None:
    h = InstallerHarness(tmp_path)
    _set_localectl(h, "us", "dvorak")
    env = {
        "HYPRLAND_INSTANCE_SIGNATURE": "",
        "XDG_CURRENT_DESKTOP": "sway",
        "XKB_DEFAULT_LAYOUT": "ru",
    }
    if xkb_variant:
        env["XKB_DEFAULT_VARIANT"] = xkb_variant

    res = h.run_with_terminal("\n", extra_env=env)

    assert res.returncode == 0, res.stderr
    assert f"Keyboard layout: {expected_layout}." in res.stdout
    assert "Keyboard layout: us" not in res.stdout
    assert f"bind {expected_shortcut} in your compositor config" in res.stdout
    assert "code:" not in res.stdout


@pytest.mark.parametrize(
    ("layout", "variant", "key"),
    [
        ("uz", "", "code:55"),
        ("uz", "latin", "V"),
        ("ma", "", "code:55"),
        ("us", "rus", "code:55"),
        ("dz", "ar", "code:55"),
        ("me", "cyrillicyz", "code:55"),
        ("me", "latinyz", "V"),
        ("us", "dvorak", "V"),
    ],
)
def test_keys_go_by_position_when_the_layout_types_no_latin_letters(layout: str, variant: str, key: str) -> None:
    assert hyprland_keys("super+shift+v", layout, variant) == (["SUPER", "SHIFT"], key)


@needs_file_permissions
def test_read_only_config_does_not_stop_the_upgrade(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    config = _config_file(h)
    config.parent.mkdir(parents=True)
    original = 'token = "test-token"\nhost = "127.0.0.1"\nport = 8765\n'
    config.write_text(original, encoding="utf-8")
    assert h.run().returncode == 0
    config.write_text(original, encoding="utf-8")
    config.chmod(0o444)
    h.log_file.unlink()

    res = h.run_with_terminal("s\n")

    assert res.returncode == 0, res.stderr
    assert config.read_text(encoding="utf-8") == original
    assert f"{config} is not writable" in res.stderr
    assert 'start_dictation_shortcut = "super+shift+v"' in res.stderr
    assert "Choose [" not in res.stdout
    assert "systemctl --user restart voice-for-terminal.service" in h.calls()


@needs_file_permissions
@pytest.mark.parametrize("managed", [False, True])
def test_read_only_compositor_config_does_not_stop_the_install(tmp_path: Path, managed: bool) -> None:
    h = InstallerHarness(tmp_path)
    conf = _hypr_file(h, "hyprland.conf", "before = 1")  # no trailing newline
    if managed:
        assert h.run_with_terminal("\ny\n").returncode == 0
        config = _config_file(h)
        config.write_text(config.read_text(encoding="utf-8").replace("super+shift+v", "super+alt+v"), encoding="utf-8")
    original = conf.read_text(encoding="utf-8")
    conf.chmod(0o444)

    res = h.run_with_terminal("\n")

    assert res.returncode == 0, res.stderr
    assert conf.read_text(encoding="utf-8") == original
    assert f"{conf} is not writable" in res.stdout + res.stderr
    assert "Add the keybind" not in res.stdout
    assert f"bind Super+{'Alt' if managed else 'Shift'}+V in your compositor config" in res.stdout
    assert _manual_command(h) in res.stdout
    assert "Pair" in res.stdout


@needs_file_permissions
@pytest.mark.parametrize("purge", [False, True])
def test_read_only_compositor_config_does_not_stop_the_removal(tmp_path: Path, purge: bool) -> None:
    h = InstallerHarness(tmp_path)
    conf = _hypr_file(h, "hyprland.conf", "before = 1\n")
    assert h.run_with_terminal("\ny\n").returncode == 0
    installed = conf.read_text(encoding="utf-8")
    conf.chmod(0o444)

    if purge:
        res = subprocess.run(
            ["bash", str(INSTALL_SCRIPT), "--uninstall", "--purge"],
            text=True,
            capture_output=True,
            env=h.env(),
            start_new_session=True,
            timeout=30,
        )
        assert "Uninstalled." in res.stdout
    else:
        config = _config_file(h)
        config.write_text(config.read_text(encoding="utf-8").replace("super+shift+v", ""), encoding="utf-8")
        res = h.run()

    assert res.returncode == 0, res.stderr
    assert conf.read_text(encoding="utf-8") == installed
    assert f"{conf} is not writable" in res.stderr
    assert "Removed the Start-Dictation keybind" not in res.stdout


def test_uninstall_keeps_and_purge_removes_the_managed_keybind(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    original = 'o.bind("SUPER + SHIFT + R", "SSH", "ssh")\n'
    lua = _hypr_file(h, "bindings.lua", original)
    assert h.run_with_terminal("\ny\n").returncode == 0
    installed = lua.read_text(encoding="utf-8")
    link_target = tmp_path / "dotfiles-bindings.lua"
    lua.rename(link_target)
    lua.symlink_to(link_target)

    def uninstall(*flags: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(INSTALL_SCRIPT), "--uninstall", *flags],
            text=True,
            capture_output=True,
            env=h.env(),
            start_new_session=True,
            timeout=30,
        )

    kept = uninstall()
    assert kept.returncode == 0, kept.stderr
    assert lua.read_text(encoding="utf-8") == installed
    assert "Kept the Start-Dictation keybind" in kept.stdout

    purged = uninstall("--purge")
    assert purged.returncode == 0, purged.stderr
    assert lua.is_symlink()
    assert lua.read_text(encoding="utf-8") == original


def test_empty_saved_shortcut_removes_managed_keybinds_on_rerun(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    original_conf = "bind = SUPER, Q, killactive\n"
    original_lua = 'o.bind("SUPER + SHIFT + R", "SSH", "ssh")\n'
    conf = _hypr_file(h, "hyprland.conf", original_conf)
    assert h.run_with_terminal("\ny\n").returncode == 0
    assert BEGIN in conf.read_text(encoding="utf-8")

    lua = _hypr_file(h, "bindings.lua", original_lua)
    assert h.run_with_terminal("y\n").returncode == 0
    assert BEGIN in lua.read_text(encoding="utf-8")

    config = _config_file(h)
    config.write_text(config.read_text(encoding="utf-8").replace("super+shift+v", ""), encoding="utf-8")

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert _shortcut(h) == ""
    assert conf.read_text(encoding="utf-8") == original_conf
    assert lua.read_text(encoding="utf-8") == original_lua
    assert MANUAL_HINT not in res.stdout
    assert f"Removed the Start-Dictation keybind from {lua}" in res.stdout
    assert f"Removed the Start-Dictation keybind from {conf}" in res.stdout


def test_missing_or_unreadable_shortcut_leaves_managed_keybind_alone(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    conf = _hypr_file(h, "hyprland.conf", "before = 1\n")
    assert h.run_with_terminal("\ny\n").returncode == 0
    installed = conf.read_text(encoding="utf-8")

    config = _config_file(h)
    without_key = "\n".join(
        line for line in config.read_text(encoding="utf-8").splitlines() if not line.startswith("start_dictation_shortcut")
    ) + "\n"
    config.write_text(without_key, encoding="utf-8")

    venv_python = h.home / ".local" / "share" / "voice-for-terminal" / ".venv" / "bin" / "python"
    real_stub = venv_python.with_name("python-real")
    venv_python.rename(real_stub)
    _write_exec(
        venv_python,
        f"""#!/usr/bin/env bash
if [[ "${{1:-}}" == "-m" && "${{2:-}}" == "voice_for_terminal.linux_shortcut" && "${{3:-}}" == "choices" ]]; then
  exit 1
fi
exec "{real_stub}" "$@"
""",
    )

    missing_res = h.run()
    assert missing_res.returncode == 0, missing_res.stderr
    assert conf.read_text(encoding="utf-8") == installed

    real_stub.rename(venv_python)
    config.write_text(without_key + 'start_dictation_shortcut = "cmd+v"\n', encoding="utf-8")
    invalid_res = h.run()
    assert invalid_res.returncode == 0, invalid_res.stderr
    assert conf.read_text(encoding="utf-8") == installed

    config.write_text(without_key + "start_dictation_shortcut = 123\n", encoding="utf-8")
    unreadable_res = h.run()
    assert unreadable_res.returncode != 0
    assert conf.read_text(encoding="utf-8") == installed


@pytest.mark.parametrize(
    "session_env",
    [
        {"HYPRLAND_INSTANCE_SIGNATURE": "sig-1"},
        {"XDG_CURRENT_DESKTOP": "Hyprland"},
        {"XDG_CURRENT_DESKTOP": "Omarchy:Hyprland"},
        {"HYPRLAND_INSTANCE_SIGNATURE": "sig-1", "XDG_CURRENT_DESKTOP": "sway"},
        {"HYPRLAND_INSTANCE_SIGNATURE": "", "XDG_CURRENT_DESKTOP": ""},
    ],
)
def test_hyprland_or_unknown_session_wires_and_updates_managed_keybind(
    tmp_path: Path, session_env: dict[str, str]
) -> None:
    h = InstallerHarness(tmp_path)
    conf = _hypr_file(h, "hyprland.conf", "before = 1\n")

    first = h.run_with_terminal("\ny\n", extra_env=session_env)
    assert first.returncode == 0, first.stderr
    assert f"bind = SUPER SHIFT, V, exec, {NOTIFY}\n" in conf.read_text(encoding="utf-8")
    assert MANUAL_HINT not in first.stdout

    config = _config_file(h)
    config.write_text(config.read_text(encoding="utf-8").replace("super+shift+v", "super+alt+v"), encoding="utf-8")

    rerun = h.run(extra_env=session_env)
    assert rerun.returncode == 0, rerun.stderr
    assert f"bind = SUPER ALT, V, exec, {NOTIFY}\n" in conf.read_text(encoding="utf-8")
    assert MANUAL_HINT not in rerun.stdout


@pytest.mark.parametrize(
    ("filename", "desktop"),
    [
        ("hyprland.conf", "sway"),
        ("bindings.lua", "sway"),
        ("hyprland.conf", "ubuntu:GNOME"),
    ],
)
def test_other_desktop_leaves_old_hyprland_files_alone_and_prints_command(
    tmp_path: Path, filename: str, desktop: str
) -> None:
    h = InstallerHarness(tmp_path)
    target = _hypr_file(h, filename, "existing = 1\n")
    assert h.run_with_terminal("\ny\n", extra_env={"HYPRLAND_INSTANCE_SIGNATURE": "sig-1"}).returncode == 0
    installed = target.read_text(encoding="utf-8")
    assert BEGIN in installed

    config = _config_file(h)
    config.write_text(config.read_text(encoding="utf-8").replace("super+shift+v", "super+alt+v"), encoding="utf-8")

    other_env = {"HYPRLAND_INSTANCE_SIGNATURE": "", "XDG_CURRENT_DESKTOP": desktop}
    rerun = h.run(extra_env=other_env)

    assert rerun.returncode == 0, rerun.stderr
    assert target.read_text(encoding="utf-8") == installed
    assert MANUAL_HINT in rerun.stdout
    assert "bind Super+Alt+V in your" in rerun.stdout
    assert _manual_command(h) in rerun.stdout


def test_other_desktop_interactive_install_does_not_prompt_for_old_hyprland_files(tmp_path: Path) -> None:
    h = InstallerHarness(tmp_path)
    original_lua = 'o.bind("SUPER + SHIFT + R", "SSH", "ssh")\n'
    original_conf = "monitor = , preferred, auto, 1\n"
    lua = _hypr_file(h, "bindings.lua", original_lua)
    conf = _hypr_file(h, "hyprland.conf", original_conf)

    res = h.run_with_terminal("\n", extra_env={"HYPRLAND_INSTANCE_SIGNATURE": "", "XDG_CURRENT_DESKTOP": "sway"})

    assert res.returncode == 0, res.stderr
    assert _shortcut(h) == "super+shift+v"
    assert lua.read_text(encoding="utf-8") == original_lua
    assert conf.read_text(encoding="utf-8") == original_conf
    assert "Add the keybind" not in res.stdout
    assert MANUAL_HINT in res.stdout
    assert "bind Super+Shift+V in your" in res.stdout
    assert _manual_command(h) in res.stdout
