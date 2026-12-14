#!/usr/bin/env bash
# VoiceBridge Linux laptop receiver installer and upgrader.
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/s10ege/voicebridge/main/install.sh | bash

set -euo pipefail

DEFAULT_REPO_URL="https://github.com/s10ege/voicebridge.git"
SERVICE_NAME="voicebridge.service"
TMP_CONFIG=""

cleanup() {
  if [[ -n "$TMP_CONFIG" && -e "$TMP_CONFIG" ]]; then
    rm -f "$TMP_CONFIG"
  fi
}
trap cleanup EXIT

info() {
  printf '[voicebridge] %s\n' "$*"
}

warn() {
  printf '[voicebridge] WARNING: %s\n' "$*" >&2
}

die() {
  printf '[voicebridge] ERROR: %s\n' "$*" >&2
  exit 1
}

usage() {
  cat <<'EOF'
VoiceBridge Linux laptop receiver installer

Usage:
  install.sh [OPTIONS]

Options:
  -h, --help       Show this help message.

Environment overrides:
  VOICEBRIDGE_REPO_URL         Git repository URL (default: https://github.com/s10ege/voicebridge.git)
  VOICEBRIDGE_HEALTH_TIMEOUT   Seconds to wait for /health (default: 300)
  VOICEBRIDGE_HEALTH_INTERVAL  Seconds between /health checks (default: 2)
EOF
}

check_platform_and_user() {
  local os_name
  os_name="$(uname -s)"
  if [[ "$os_name" != "Linux" ]]; then
    die "VoiceBridge laptop receiver requires Linux (detected: $os_name)."
  fi

  if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
    die "Run this installer as your normal user, not root. It installs into ~/.local/share/voicebridge and systemd --user, and prompts with sudo only if needed."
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

format_local_url() {
  local host="$1"
  local port="$2"
  local local_host="$host"

  if [[ -z "$local_host" || "$local_host" == "0.0.0.0" || "$local_host" == "::" ]]; then
    local_host="127.0.0.1"
  fi

  if [[ "$local_host" == *:* ]]; then
    printf 'http://[%s]:%s\n' "$local_host" "$port"
  else
    printf 'http://%s:%s\n' "$local_host" "$port"
  fi
}

line_matches_target() {
  local line="$1"
  local target="$2"
  [[ " $line " == *" $target "* || " $line " == *" $target/"* ]]
}

serve_route_exists() {
  local target_url="$1"
  local serve_status_out=""
  local line

  serve_status_out="$(tailscale serve status </dev/null 2>/dev/null || true)"
  while IFS= read -r line; do
    if line_matches_target "$line" "$target_url"; then
      return 0
    fi
  done <<<"$serve_status_out"

  return 1
}

check_install_prerequisites() {
  local -a failures=()
  local ts_status_out=""
  local ts_status_rc=0
  local has_uv=0
  local has_py311=0

  if [[ -z "${WAYLAND_DISPLAY:-}" && "${XDG_SESSION_TYPE:-}" != "wayland" ]]; then
    failures+=(
      "Wayland session not detected (WAYLAND_DISPLAY is unset and XDG_SESSION_TYPE is not 'wayland'). VoiceBridge pastes into Wayland windows; run this installer inside a Wayland desktop session."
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
      "systemctl is not installed. VoiceBridge installs and runs as a systemd user service."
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

  if ! command -v tailscale >/dev/null 2>&1; then
    failures+=(
      "Tailscale is not installed. Install it from https://tailscale.com/download/linux and sign in with: sudo tailscale up"
    )
  else
    set +e
    ts_status_out="$(tailscale status --json </dev/null 2>&1)"
    ts_status_rc=$?
    set -e

    if [[ "$ts_status_rc" -ne 0 ]]; then
      failures+=(
        "Tailscale is not running or reachable (${ts_status_out%%$'\n'*}). Start tailscaled and sign in: sudo systemctl enable --now tailscaled && sudo tailscale up"
      )
    elif ! grep -Eq '"BackendState"[[:space:]]*:[[:space:]]*"Running"' <<<"$ts_status_out"; then
      failures+=(
        "Tailscale is installed but not signed in or connected. Sign in with: sudo tailscale up"
      )
    fi
  fi

  if [[ "${#failures[@]}" -gt 0 ]]; then
    printf '[voicebridge] Prerequisite check failed:\n' >&2
    local item
    for item in "${failures[@]}"; do
      printf '  - %s\n' "$item" >&2
    done
    exit 1
  fi
}

sync_repository() {
  local repo_url="$1"
  local install_dir="$2"

  if [[ -d "$install_dir/.git" ]]; then
    info "Upgrading existing VoiceBridge checkout in $install_dir..."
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

  info "Cloning VoiceBridge into $install_dir..."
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

generate_token() {
  local python_bin="$1"
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32
  else
    "$python_bin" -c 'import secrets; print(secrets.token_hex(32))' </dev/null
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
  local token
  token="$(generate_token "$venv_python")"
  if [[ -z "$token" ]]; then
    die "Failed to generate bearer token."
  fi

  TMP_CONFIG="$(
    umask 077
    mktemp "$config_dir/config.toml.tmp.XXXXXX"
  )"

  "$venv_python" - "$example_config" "$TMP_CONFIG" "$token" <<'PY'
import sys

src, dst, token = sys.argv[1], sys.argv[2], sys.argv[3]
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

read_config_values() {
  local python_bin="$1"
  local config_file="$2"

  "$python_bin" - "$config_file" <<'PY'
import sys
import tomllib

path = sys.argv[1]
try:
    with open(path, "rb") as f:
        data = tomllib.load(f)
except (OSError, tomllib.TOMLDecodeError) as exc:
    sys.exit(f"Failed to read {path}: {exc}")

host = data.get("host", "127.0.0.1")
port = data.get("port", 8765)
token = data.get("token", "")

if not isinstance(host, str) or "\n" in host or "\r" in host:
    sys.exit(f"Invalid 'host' in {path}: expected a single-line string")
if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
    sys.exit(f"Invalid 'port' in {path}: expected integer 1..65535")
if not isinstance(token, str) or "\n" in token or "\r" in token:
    sys.exit(f"Invalid 'token' in {path}: expected a single-line string")
if not token.strip():
    sys.exit(
        f"'token' is empty in {path}. "
        "Set a non-empty bearer token (for example from: openssl rand -hex 32) and re-run."
    )

print(host)
print(port)
PY
}

install_systemd_service() {
  local install_dir="$1"
  local systemd_dir="$2"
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
  systemctl --user restart "$SERVICE_NAME" </dev/null

  if [[ -n "${WAYLAND_DISPLAY:-}" ]]; then
    local systemd_env=""
    systemd_env="$(systemctl --user show-environment </dev/null 2>/dev/null || true)"
    if ! grep -q '^WAYLAND_DISPLAY=' <<<"$systemd_env"; then
      warn "WAYLAND_DISPLAY is not yet in your systemd user environment."
      warn "To allow pasting from the service, run: systemctl --user import-environment WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE"
    fi
  fi
}

configure_tailscale_serve() {
  local local_url="$1"
  local serve_out=""
  local serve_rc=0
  local enable_hint="Open https://login.tailscale.com/admin/dns, enable MagicDNS and HTTPS Certificates (and approve Serve if Tailscale printed a link above), then re-run this installer."

  info "Exposing $local_url over Tailscale HTTPS..."

  set +e
  serve_out="$(tailscale serve --bg "$local_url" </dev/null 2>&1 | tee /dev/stderr)"
  serve_rc=$?
  set -e

  if [[ "$serve_rc" -ne 0 ]] && is_tailscale_operator_error "$serve_out"; then
    if ! grant_tailscale_operator; then
      exit 1
    fi
    set +e
    serve_out="$(tailscale serve --bg "$local_url" </dev/null 2>&1 | tee /dev/stderr)"
    serve_rc=$?
    set -e
  fi

  if [[ "$serve_rc" -ne 0 ]]; then
    if is_tailscale_https_error "$serve_out"; then
      die "Tailscale HTTPS certificates (or Serve) are not enabled on your tailnet. $enable_hint"
    fi
    die "tailscale serve failed (exit $serve_rc)."
  fi

  if ! serve_route_exists "$local_url"; then
    die "tailscale serve did not create an HTTPS route for $local_url. $enable_hint"
  fi
}

wait_for_health() {
  local local_url="$1"
  local timeout_sec="$2"
  local interval_sec="$3"
  local health_url="${local_url}/health"
  local deadline
  local health_body=""
  local n_restarts=""

  if ! [[ "$timeout_sec" =~ ^[0-9]+$ ]]; then
    die "VOICEBRIDGE_HEALTH_TIMEOUT must be a non-negative integer (got: $timeout_sec)."
  fi

  info "Waiting for receiver at $health_url (first run downloads the ~1.6 GB Whisper model and may take a few minutes)..."
  deadline=$(( $(date +%s) + timeout_sec ))

  while true; do
    health_body="$(curl -fsS --max-time 2 "$health_url" </dev/null 2>/dev/null || true)"
    if grep -Eq '"ok"[[:space:]]*:[[:space:]]*true' <<<"$health_body"; then
      info "Receiver is healthy ($health_url)."
      return 0
    fi

    n_restarts="$(systemctl --user show -p NRestarts --value "$SERVICE_NAME" </dev/null 2>/dev/null || true)"
    if [[ "$n_restarts" =~ ^[1-9][0-9]*$ ]] || systemctl --user is-failed --quiet "$SERVICE_NAME" </dev/null 2>/dev/null; then
      die "$SERVICE_NAME crashed before becoming healthy. Inspect logs with: journalctl --user -u $SERVICE_NAME -n 50 --no-pager"
    fi

    if [[ "$(date +%s)" -ge "$deadline" ]]; then
      die "Timed out after ${timeout_sec}s waiting for $health_url. On first launch, the Whisper model download may still be running; check progress with: journalctl --user -u $SERVICE_NAME -f"
    fi

    sleep "$interval_sec"
  done
}

run_install() {
  local repo_url="${VOICEBRIDGE_REPO_URL:-$DEFAULT_REPO_URL}"
  local install_dir="$HOME/.local/share/voicebridge"
  local config_dir="$HOME/.config/voicebridge"
  local systemd_dir="$HOME/.config/systemd/user"
  local health_timeout="${VOICEBRIDGE_HEALTH_TIMEOUT:-300}"
  local health_interval="${VOICEBRIDGE_HEALTH_INTERVAL:-2}"
  local venv_python="$install_dir/.venv/bin/python"
  local config_file="$config_dir/config.toml"

  check_platform_and_user
  check_install_prerequisites

  sync_repository "$repo_url" "$install_dir"
  install_python_package "$install_dir"
  ensure_config "$install_dir" "$config_dir" "$venv_python"

  local cfg_lines
  if ! cfg_lines="$(read_config_values "$venv_python" "$config_file")"; then
    exit 1
  fi

  local host=""
  local port=""
  {
    IFS= read -r host
    IFS= read -r port
  } <<<"$cfg_lines"

  local local_url
  local_url="$(format_local_url "$host" "$port")"

  install_systemd_service "$install_dir" "$systemd_dir"

  configure_tailscale_serve "$local_url"

  wait_for_health "$local_url" "$health_timeout" "$health_interval"

  printf '\n'
  printf 'VoiceBridge laptop receiver is ready.\n'
  printf '\n'

  local pair_bin="$install_dir/.venv/bin/voicebridge-pair"

  if [[ -x "$pair_bin" ]]; then
    "$pair_bin" --config "$config_file" </dev/null
  else
    "$venv_python" -m voicebridge.pair --config "$config_file" </dev/null
  fi

  printf '\n'
  printf 'Config file : %s\n' "$config_file"
  printf 'Pair again  : %s\n' "$pair_bin"
  printf 'Manual token: %s --show-token\n' "$pair_bin"
  printf 'Service logs: journalctl --user -u %s -f\n' "$SERVICE_NAME"
  printf 'Upgrade     : re-run this installer (keeps your config.toml)\n'
  printf 'Uninstall   : https://github.com/s10ege/voicebridge#uninstall\n'
}

main() {
  while [[ "$#" -gt 0 ]]; do
    case "$1" in
      -h|--help)
        usage
        exit 0
        ;;
      *)
        printf '[voicebridge] ERROR: Unknown option: %s\n\n' "$1" >&2
        usage >&2
        exit 2
        ;;
    esac
    shift
  done

  run_install
}

main "$@"
