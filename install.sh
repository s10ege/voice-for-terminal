#!/usr/bin/env bash
# /voice for terminal Linux laptop receiver installer and upgrader.
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.sh | bash

set -euo pipefail

DEFAULT_REPO_URL="https://github.com/s10ege/voice-for-terminal.git"
SERVICE_NAME="voice-for-terminal.service"
TAILSCALE_ENABLE_HINT="Open https://login.tailscale.com/admin/dns, enable MagicDNS and HTTPS Certificates (and approve Serve if Tailscale printed a link above), then re-run this installer."
TMP_CONFIG=""

cleanup() {
  if [[ -n "$TMP_CONFIG" && -e "$TMP_CONFIG" ]]; then
    rm -f "$TMP_CONFIG"
  fi
}
trap cleanup EXIT

info() {
  printf '[/voice for terminal] %s\n' "$*"
}

warn() {
  printf '[/voice for terminal] WARNING: %s\n' "$*" >&2
}

die() {
  printf '[/voice for terminal] ERROR: %s\n' "$*" >&2
  exit 1
}

usage() {
  cat <<'EOF'
/voice for terminal Linux laptop receiver installer

Usage:
  install.sh [OPTIONS]

Options:
  -h, --help       Show this help message.

Environment overrides:
  VOICE_FOR_TERMINAL_REPO_URL         Git repository URL (default: https://github.com/s10ege/voice-for-terminal.git)
  VOICE_FOR_TERMINAL_HEALTH_TIMEOUT   Seconds to wait for /health (default: 300)
  VOICE_FOR_TERMINAL_HEALTH_INTERVAL  Seconds between /health checks (default: 2)
EOF
}

check_platform_and_user() {
  local os_name
  os_name="$(uname -s)"
  if [[ "$os_name" != "Linux" ]]; then
    die "/voice for terminal laptop receiver requires Linux (detected: $os_name)."
  fi

  if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
    die "Run this installer as your normal user, not root. It installs into ~/.local/share/voice-for-terminal and systemd --user, and prompts with sudo only if needed."
  fi

  if [[ -z "${HOME:-}" ]]; then
    die "HOME is not set."
  fi
}

python_is_311_plus() {
  local py_bin="$1"
  [[ -x "$py_bin" ]] || return 1
  "$py_bin" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' </dev/null >/dev/null 2>&1
}

has_nvidia_driver() {
  if command -v nvidia-smi >/dev/null 2>&1; then
    nvidia-smi -L </dev/null >/dev/null 2>&1
    return $?
  fi

  if [[ -e /dev/nvidiactl || -e /proc/driver/nvidia/version ]]; then
    local ld_out=""
    if command -v ldconfig >/dev/null 2>&1; then
      ld_out="$(ldconfig -p 2>/dev/null || true)"
      if grep -q 'libcuda\.so\.1' <<<"$ld_out"; then
        return 0
      fi
    fi
  fi

  return 1
}

is_tailscale_operator_error() {
  local msg="$1"
  grep -Eiq 'operator|access denied|permission denied|must be root|require.*root' <<<"$msg"
}

is_tailscale_https_error() {
  local msg="$1"
  grep -Eiq 'https.*not enabled|enable https|https certificates|magicdns|serve is not enabled|not enabled on your tailnet' <<<"$msg"
}

grant_tailscale_operator() {
  local current_user
  current_user="${USER:-$(id -un)}"

  info "Tailscale requires operator permission for '$current_user' to manage 'tailscale serve' without root."
  info "Running sudo only for: sudo tailscale set --operator=$current_user"

  if ! command -v sudo >/dev/null 2>&1; then
    warn "sudo is not installed. Run as root: tailscale set --operator=$current_user"
    return 1
  fi

  if ( exec </dev/null; sudo -n true >/dev/null 2>&1 ); then
    ( exec </dev/null; sudo tailscale set --operator="$current_user" )
  elif ( : </dev/tty ) 2>/dev/null; then
    ( exec </dev/null; sudo tailscale set --operator="$current_user" )
  else
    warn "Cannot prompt for a sudo password in a non-interactive shell."
    warn "Run: sudo tailscale set --operator=$current_user"
    warn "Then re-run this installer."
    return 1
  fi
}

check_install_prerequisites() {
  local -a failures=()
  local has_uv=0
  local has_py311=0

  if [[ -z "${WAYLAND_DISPLAY:-}" && "${XDG_SESSION_TYPE:-}" != "wayland" ]]; then
    failures+=(
      "Wayland session not detected (WAYLAND_DISPLAY is unset and XDG_SESSION_TYPE is not 'wayland'). /voice for terminal pastes into Wayland windows; run this installer inside a Wayland desktop session."
    )
  fi

  if ! command -v git >/dev/null 2>&1; then
    failures+=(
      "git is not installed. Install git with your package manager (for example: sudo pacman -S git, sudo apt install git, or sudo dnf install git)."
    )
  fi

  if ! command -v curl >/dev/null 2>&1; then
    failures+=(
      "curl is not installed. Install curl with your package manager (for example: sudo pacman -S curl, sudo apt install curl, or sudo dnf install curl)."
    )
  fi

  if ! command -v systemctl >/dev/null 2>&1; then
    failures+=(
      "systemctl is not installed. /voice for terminal installs and runs as a systemd user service."
    )
  elif ! systemctl --user show-environment </dev/null >/dev/null 2>&1; then
    failures+=(
      "Cannot reach your systemd user session (systemctl --user failed). Run this from a normal graphical login session with XDG_RUNTIME_DIR set."
    )
  fi

  if command -v uv >/dev/null 2>&1; then
    has_uv=1
  fi
  if command -v python3 >/dev/null 2>&1 && python_is_311_plus "$(command -v python3)"; then
    has_py311=1
  fi
  if [[ "$has_uv" -eq 0 && "$has_py311" -eq 0 ]]; then
    failures+=(
      "Python 3.11+ or uv is required. Install uv (https://docs.astral.sh/uv/) or Python 3.11+ with venv/pip."
    )
  fi

  if command -v omarchy-clipboard-paste-text >/dev/null 2>&1; then
    :
  elif command -v wl-copy >/dev/null 2>&1 && command -v wtype >/dev/null 2>&1; then
    :
  elif command -v wl-copy >/dev/null 2>&1; then
    failures+=(
      "Paste tool 'wtype' is missing (wl-copy is installed). Install wtype (for example: sudo pacman -S wtype, sudo apt install wtype, or sudo dnf install wtype)."
    )
  elif command -v wtype >/dev/null 2>&1; then
    failures+=(
      "Paste tool 'wl-copy' is missing (wtype is installed). Install wl-clipboard (for example: sudo pacman -S wl-clipboard, sudo apt install wl-clipboard, or sudo dnf install wl-clipboard)."
    )
  else
    failures+=(
      "No supported Wayland paste tool found (need omarchy-clipboard-paste-text, or wl-copy + wtype). Install wl-clipboard and wtype (for example: sudo pacman -S wl-clipboard wtype, sudo apt install wl-clipboard wtype, or sudo dnf install wl-clipboard wtype)."
    )
  fi

  if [[ "${#failures[@]}" -gt 0 ]]; then
    printf '[/voice for terminal] Prerequisite check failed:\n' >&2
    local item
    for item in "${failures[@]}"; do
      printf '  - %s\n' "$item" >&2
    done
    exit 1
  fi
}

# Tailscale is optional (only for use away from the local Wi-Fi). Succeeds when it is
# installed, running and signed in.
tailscale_is_ready() {
  local status_out=""
  command -v tailscale >/dev/null 2>&1 || return 1
  status_out="$(tailscale status --json </dev/null 2>/dev/null)" || return 1
  grep -Eq '"BackendState"[[:space:]]*:[[:space:]]*"Running"' <<<"$status_out"
}

sync_repository() {
  local repo_url="$1"
  local install_dir="$2"

  if [[ -d "$install_dir/.git" ]]; then
    info "Upgrading existing /voice for terminal checkout in $install_dir..."
    if ! git -C "$install_dir" pull --ff-only </dev/null; then
      die "Could not fast-forward $install_dir. Commit, stash, or remove local changes there and re-run."
    fi
    return 0
  fi

  if [[ -e "$install_dir" ]]; then
    if [[ -d "$install_dir" ]] && [[ -z "$(ls -A "$install_dir")" ]]; then
      rmdir "$install_dir"
    else
      die "$install_dir already exists and is not a git repository. Move or remove it and re-run."
    fi
  fi

  info "Cloning /voice for terminal into $install_dir..."
  mkdir -p "$(dirname "$install_dir")"
  git clone "$repo_url" "$install_dir" </dev/null
}

install_python_package() {
  local install_dir="$1"
  local venv_dir="$install_dir/.venv"
  local venv_python="$venv_dir/bin/python"
  local use_uv=0
  local install_spec=""

  if command -v uv >/dev/null 2>&1; then
    use_uv=1
  fi

  if ! python_is_311_plus "$venv_python"; then
    info "Creating Python virtualenv in $venv_dir..."
    if [[ "$use_uv" -eq 1 ]]; then
      uv venv --python 3.12 "$venv_dir" </dev/null
    else
      if ! python3 -m venv "$venv_dir" </dev/null; then
        die "Failed to create virtualenv with python3 -m venv. Install your distro's python3-venv package or install uv (https://docs.astral.sh/uv/)."
      fi
    fi
  fi

  if has_nvidia_driver; then
    install_spec="$install_dir/laptop[cuda]"
    info "NVIDIA driver detected; installing receiver with CUDA support..."
  else
    install_spec="$install_dir/laptop"
    info "No NVIDIA driver detected; installing CPU-only receiver..."
  fi

  if [[ "$use_uv" -eq 1 ]]; then
    uv pip install --python "$venv_python" -e "$install_spec" </dev/null
  else
    "$venv_python" -m pip install -e "$install_spec" </dev/null
  fi
}

ensure_config() {
  local install_dir="$1"
  local config_dir="$2"
  local venv_python="$3"
  local config_file="$config_dir/config.toml"
  local example_config="$install_dir/laptop/config.example.toml"

  if [[ -f "$config_file" ]]; then
    info "Keeping existing config at $config_file."
    return 0
  fi

  if [[ ! -f "$example_config" ]]; then
    die "Missing example config at $example_config."
  fi

  mkdir -p "$config_dir"

  TMP_CONFIG="$(
    umask 077
    mktemp "$config_dir/config.toml.tmp.XXXXXX"
  )"

  "$venv_python" - "$example_config" "$TMP_CONFIG" <<'PY'
import secrets
import sys

src, dst = sys.argv[1], sys.argv[2]
token = secrets.token_hex(32)
with open(src, "r", encoding="utf-8") as f:
    lines = f.readlines()

replaced = False
out = []
for line in lines:
    if not replaced and line.strip() == 'token = ""':
        out.append(f'token = "{token}"\n')
        replaced = True
    else:
        out.append(line)

if not replaced:
    sys.exit("Could not find 'token = \"\"' placeholder in config.example.toml")

with open(dst, "w", encoding="utf-8") as f:
    f.writelines(out)
PY

  chmod 600 "$TMP_CONFIG"
  mv "$TMP_CONFIG" "$config_file"
  TMP_CONFIG=""
  info "Created $config_file (mode 600) with a freshly generated bearer token."
}

ensure_certificate() {
  local venv_python="$1"
  local config_file="$2"

  "$venv_python" -m voice_for_terminal.tls --config "$config_file" </dev/null \
    || die "Could not create the receiver certificate. Check the output above and re-run."
}

# Explains and, with the user's agreement, opens the receiver's port for the local network
# only. Never fatal: when it cannot be done it prints the exact commands to run.
open_firewall_for_local_network() {
  local venv_python="$1"
  local config_file="$2"

  "$venv_python" -m voice_for_terminal.firewall --config "$config_file" || \
    warn "The firewall may still block your iPhone. Run the commands above, then pair."
}

read_local_url() {
  local python_bin="$1"
  local config_file="$2"

  "$python_bin" - "$config_file" <<'PY'
import sys

from voice_for_terminal.config import ConfigError, load_config
from voice_for_terminal.pair import format_local_target

try:
    config = load_config(sys.argv[1])
    config.validate_for_server()
except ConfigError as exc:
    sys.exit(f"[/voice for terminal] ERROR: Invalid config {sys.argv[1]}: {exc}")

print(format_local_target(config.host, config.port))
PY
}

receiver_answers() {
  local health_body
  health_body="$(curl -fsS --max-time 2 "$1" </dev/null 2>/dev/null || true)"
  grep -Eq '"ok"[[:space:]]*:[[:space:]]*true' <<<"$health_body"
}

install_systemd_service() {
  local install_dir="$1"
  local systemd_dir="$2"
  local health_url="$3/health"
  local unit_src="$install_dir/laptop/systemd/$SERVICE_NAME"
  local unit_dst="$systemd_dir/$SERVICE_NAME"

  if [[ ! -f "$unit_src" ]]; then
    die "Missing systemd unit file at $unit_src."
  fi

  info "Installing and starting $SERVICE_NAME..."
  mkdir -p "$systemd_dir"
  cp "$unit_src" "$unit_dst"
  systemctl --user daemon-reload </dev/null
  systemctl --user enable "$SERVICE_NAME" </dev/null
  systemctl --user stop "$SERVICE_NAME" </dev/null
  if receiver_answers "$health_url"; then
    die "A stale Receiver still answers at $health_url after stopping $SERVICE_NAME, so the new one cannot use the port. Find it with: ss -ltnp. Stop it, then re-run this installer. Service logs: journalctl --user -u $SERVICE_NAME -n 50 --no-pager"
  fi
  systemctl --user restart "$SERVICE_NAME" </dev/null

  if [[ -n "${WAYLAND_DISPLAY:-}" ]]; then
    local systemd_env=""
    systemd_env="$(systemctl --user show-environment </dev/null 2>/dev/null || true)"
    if ! grep -q '^WAYLAND_DISPLAY=' <<<"$systemd_env"; then
      warn "WAYLAND_DISPLAY is not yet in your systemd user environment."
      warn "To allow pasting from the service, run: systemctl --user import-environment WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE && systemctl --user restart $SERVICE_NAME"
      warn "To keep it across logins, run that import-environment command from your session autostart (for example exec-once in Hyprland)."
    fi
  fi
}

# Like `tee /dev/stderr`, but writes through the inherited stderr: tee reopens
# /dev/stderr with O_TRUNC, which wipes a redirected install log.
tee_to_stderr() {
  local line
  while IFS= read -r line || [[ -n "$line" ]]; do
    printf '%s\n' "$line" >&2
    printf '%s\n' "$line"
  done
}

check_tailscale_root() {
  local python_bin="$1"
  local local_url="$2"

  "$python_bin" - "$local_url" <<'PY'
import json
import subprocess
import sys

target = sys.argv[1]
try:
    status = subprocess.run(
        ["tailscale", "serve", "status", "--json"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, check=True,
    )
    config = json.loads(status.stdout) or {}
except (OSError, subprocess.SubprocessError, ValueError) as exc:
    sys.exit(f"[/voice for terminal] ERROR: Cannot read tailscale serve status --json: {exc}")


def refuse(reason):
    sys.exit(
        f"[/voice for terminal] ERROR: Tailscale port 443 already {reason}. No Serve configuration was changed. "
        f"To replace it yourself, run: tailscale serve --bg --https=443 --set-path=/ {target}"
    )


scopes = [config, *config.get("Foreground", {}).values()]
existing = False
for scope in scopes:
    listener = scope.get("TCP", {}).get("443")
    if listener and not listener.get("HTTPS"):
        sys.exit(
            "[/voice for terminal] ERROR: Tailscale port 443 already has a different listener. "
            "Inspect it with tailscale serve status before configuring /voice for terminal. "
            "No Serve configuration was changed."
        )
    for host_port, web in scope.get("Web", {}).items():
        if not host_port.endswith(":443"):
            continue
        handlers = web.get("Handlers", {})
        if "/" in handlers:
            if handlers["/"].get("Proxy") != target:
                refuse("has a root handler for another application")
            existing = True

if not existing:
    for scope in scopes:
        if any(hp.endswith(":443") and enabled for hp, enabled in scope.get("AllowFunnel", {}).items()):
            refuse("has Funnel enabled for other handlers")
print("existing" if existing else "missing")
PY
}

configure_tailscale_serve() {
  local local_url="$1"
  local python_bin="$2"
  local serve_out=""
  local serve_rc=0
  local root_state
  local attempt

  info "Exposing $local_url over Tailscale HTTPS..."

  for attempt in 1 2; do
    if ! root_state="$(check_tailscale_root "$python_bin" "$local_url")"; then
      exit 1
    fi
    if [[ "$root_state" == "existing" ]]; then
      return 0
    fi

    set +e
    serve_out="$(tailscale serve --bg "$local_url" </dev/null 2>&1 | tee_to_stderr)"
    serve_rc=$?
    set -e

    if [[ "$attempt" -eq 1 && "$serve_rc" -ne 0 ]] && is_tailscale_operator_error "$serve_out"; then
      if ! grant_tailscale_operator; then
        exit 1
      fi
    else
      break
    fi
  done

  if [[ "$serve_rc" -ne 0 ]]; then
    if is_tailscale_https_error "$serve_out"; then
      die "Tailscale HTTPS certificates (or Serve) are not enabled on your tailnet. $TAILSCALE_ENABLE_HINT"
    fi
    die "tailscale serve failed (exit $serve_rc)."
  fi
}

tailscale_routes_to_receiver() {
  local python_bin="$1"
  local config_file="$2"

  "$python_bin" - "$config_file" <<'PY'
import sys

from voice_for_terminal.config import load_config
from voice_for_terminal.pair import PairError, discover_tailscale_https_url

config = load_config(sys.argv[1])
try:
    discover_tailscale_https_url(host=config.host, port=config.port)
except PairError:
    sys.exit(1)
PY
}

wait_for_health() {
  local local_url="$1"
  local timeout_sec="$2"
  local interval_sec="$3"
  local pair_bin="$4"
  local health_url="${local_url}/health"
  local deadline
  local n_restarts=""
  local active_state=""
  local sub_state=""

  if ! [[ "$timeout_sec" =~ ^[0-9]+$ ]]; then
    die "VOICE_FOR_TERMINAL_HEALTH_TIMEOUT must be a non-negative integer (got: $timeout_sec)."
  fi

  info "Waiting for receiver at $health_url (first run downloads the Whisper model, up to ~1.6 GB, and may take a few minutes)..."
  deadline=$(( $(date +%s) + timeout_sec ))

  while true; do
    n_restarts="$(systemctl --user show -p NRestarts --value "$SERVICE_NAME" </dev/null 2>/dev/null || true)"
    active_state="$(systemctl --user show -p ActiveState --value "$SERVICE_NAME" </dev/null 2>/dev/null || true)"
    if [[ "$n_restarts" =~ ^[1-9][0-9]*$ || "$active_state" == "inactive" ]] || systemctl --user is-failed --quiet "$SERVICE_NAME" </dev/null 2>/dev/null; then
      die "$SERVICE_NAME stopped or crashed before becoming healthy. A stale Receiver may still be holding the port (a health response from it does not mean this install worked); look for it with: ss -ltnp. Inspect logs with: journalctl --user -u $SERVICE_NAME -n 50 --no-pager"
    fi

    sub_state="$(systemctl --user show -p SubState --value "$SERVICE_NAME" </dev/null 2>/dev/null || true)"
    if [[ "$active_state" == "active" && "$sub_state" == "running" && "$n_restarts" == "0" ]] && receiver_answers "$health_url"; then
      info "Receiver is healthy ($health_url)."
      return 0
    fi

    if [[ "$(date +%s)" -ge "$deadline" ]]; then
      die "Timed out after ${timeout_sec}s waiting for $health_url. On first launch, the Whisper model download may still be running; check progress with: journalctl --user -u $SERVICE_NAME -f. When the receiver is up, pair your iPhone with: $pair_bin"
    fi

    sleep "$interval_sec"
  done
}

show_expected_speed() {
  local speed_bin="$1"
  local config_file="$2"

  info "Timing the sample Clip to estimate how long a Dictation takes to become a Transcript here..."
  if ! "$speed_bin" --config "$config_file" </dev/null; then
    warn "Could not measure the expected speed. Try again later with: $speed_bin"
  fi
}

run_install() {
  local repo_url="${VOICE_FOR_TERMINAL_REPO_URL:-$DEFAULT_REPO_URL}"
  local install_dir="$HOME/.local/share/voice-for-terminal"
  local config_dir="$HOME/.config/voice-for-terminal"
  local systemd_dir="$HOME/.config/systemd/user"
  local health_timeout="${VOICE_FOR_TERMINAL_HEALTH_TIMEOUT:-300}"
  local health_interval="${VOICE_FOR_TERMINAL_HEALTH_INTERVAL:-2}"
  local venv_python="$install_dir/.venv/bin/python"
  local config_file="$config_dir/config.toml"

  check_platform_and_user
  check_install_prerequisites

  sync_repository "$repo_url" "$install_dir"
  install_python_package "$install_dir"
  ensure_config "$install_dir" "$config_dir" "$venv_python"

  local local_url
  if ! local_url="$(read_local_url "$venv_python" "$config_file")"; then
    exit 1
  fi

  # Before the service starts, so the installer and the receiver never both create it.
  ensure_certificate "$venv_python" "$config_file"

  install_systemd_service "$install_dir" "$systemd_dir" "$local_url"

  open_firewall_for_local_network "$venv_python" "$config_file"

  local tailscale_serving=0
  if tailscale_is_ready; then
    if ( configure_tailscale_serve "$local_url" "$venv_python" ); then
      if tailscale_routes_to_receiver "$venv_python" "$config_file"; then
        tailscale_serving=1
      else
        warn "Tailscale Serve is not routing HTTPS to $local_url, so pairing covers your local Wi-Fi only. If tailscale serve status shows separate /health or /dictate handlers, remove them. $TAILSCALE_ENABLE_HINT"
      fi
    else
      warn "Tailscale was not set up, so pairing covers your local Wi-Fi only. Fix the problem above and re-run this installer to add it."
    fi
  else
    info "Tailscale is not installed or not signed in; skipping it (optional, see the end of this output)."
  fi

  local pair_bin="$install_dir/.venv/bin/voice-for-terminal-pair"
  wait_for_health "$local_url" "$health_timeout" "$health_interval" "$pair_bin"

  local speed_bin="$install_dir/.venv/bin/voice-for-terminal-speed"
  show_expected_speed "$speed_bin" "$config_file"

  printf '\n'
  if ! "$pair_bin" --config "$config_file" </dev/null; then
    die "Could not show the pairing QR code. Check the error above."
  fi

  printf '\n'
  printf '/voice for terminal laptop receiver is ready.\n'
  printf '\n'
  printf 'Config file : %s\n' "$config_file"
  printf 'Pair again  : %s\n' "$pair_bin"
  printf 'Manual token: %s --show-token\n' "$pair_bin"
  printf 'Service logs: journalctl --user -u %s -f\n' "$SERVICE_NAME"
  printf 'Upgrade     : re-run this installer (keeps your config.toml)\n'
  printf 'Uninstall   : https://github.com/s10ege/voice-for-terminal#uninstall\n'
  printf '\n'
  printf 'Dictate with your iPhone on the same Wi-Fi as this computer. Nothing else to install.\n'
  if [[ "$tailscale_serving" -eq 1 ]]; then
    printf 'Tailscale is set up too, so dictation also works away from this Wi-Fi.\n'
  else
    printf 'Optional: to dictate away from this Wi-Fi, or on a network that blocks devices from\n'
    printf 'reaching each other, install Tailscale on this computer and your iPhone, sign in, and\n'
    printf 're-run this installer.\n'
  fi
}

main() {
  while [[ "$#" -gt 0 ]]; do
    case "$1" in
      -h|--help)
        usage
        exit 0
        ;;
      *)
        printf '[/voice for terminal] ERROR: Unknown option: %s\n\n' "$1" >&2
        usage >&2
        exit 2
        ;;
    esac
  done

  run_install
}

main "$@"
