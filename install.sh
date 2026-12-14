#!/usr/bin/env bash
# VoiceBridge Linux laptop receiver installer, upgrader, and uninstaller.
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/s10ege/voicebridge/main/install.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/s10ege/voicebridge/main/install.sh | bash -s -- --uninstall

set -euo pipefail

DEFAULT_REPO_URL="https://github.com/s10ege/voicebridge.git"
SERVICE_NAME="voicebridge.service"
TMP_CONFIG=""
TAILSCALE_HTTPS_URL=""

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
  --uninstall      Stop and remove the systemd user service, Tailscale Serve
                   route, and ~/.local/share/voicebridge. Keeps config.toml.
  --purge-config   With --uninstall, also remove ~/.config/voicebridge/config.toml.
  -h, --help       Show this help message.

Environment overrides:
  VOICEBRIDGE_REPO_URL         Git repository URL (default: https://github.com/s10ege/voicebridge.git)
  VOICEBRIDGE_BRANCH           Optional git branch to clone
  VOICEBRIDGE_INSTALL_DIR      Install directory (default: ~/.local/share/voicebridge)
  VOICEBRIDGE_CONFIG_DIR       Config directory (default: ~/.config/voicebridge)
  VOICEBRIDGE_SYSTEMD_DIR      systemd user unit dir (default: ~/.config/systemd/user)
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

extract_serve_https_url() {
  local serve_text="$1"
  local target_url="$2"
  local current_url=""
  local first_url=""
  local line
  local candidate

  while IFS= read -r line; do
    if [[ "$line" =~ (https://[^[:space:]]+) ]]; then
      candidate="${BASH_REMATCH[1]%/}"
      current_url="$candidate"
      if [[ -z "$first_url" ]]; then
        first_url="$candidate"
      fi
    fi
    if [[ -n "$current_url" ]] && line_matches_target "$line" "$target_url"; then
      printf '%s\n' "$current_url"
      return 0
    fi
  done <<<"$serve_text"

  if [[ -n "$first_url" ]]; then
    printf '%s\n' "$first_url"
    return 0
  fi

  return 1
}

extract_serve_port_for_target() {
  local serve_text="$1"
  local target_url="$2"
  local current_url=""
  local line
  local hostport

  while IFS= read -r line; do
    if [[ "$line" =~ (https://[^[:space:]]+) ]]; then
      current_url="${BASH_REMATCH[1]%/}"
    fi
    if [[ -n "$current_url" ]] && line_matches_target "$line" "$target_url"; then
      hostport="${current_url#https://}"
      hostport="${hostport%%/*}"
      if [[ "$hostport" == *:* ]]; then
        printf '%s\n' "${hostport##*:}"
      else
        printf '443\n'
      fi
      return 0
    fi
  done <<<"$serve_text"

  return 1
}

extract_dns_name_from_status_json() {
  local python_bin="$1"
  local status_json="$2"
  "$python_bin" -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(1)
dns = (data.get("Self") or {}).get("DNSName") or ""
dns = dns.strip().rstrip(".")
if not dns:
    sys.exit(1)
print(f"https://{dns}")
' <<<"$status_json" 2>/dev/null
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
  local branch="$2"
  local install_dir="$3"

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
  if [[ -n "$branch" ]]; then
    git clone --branch "$branch" "$repo_url" "$install_dir" </dev/null
  else
    git clone "$repo_url" "$install_dir" </dev/null
  fi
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

read_host_port_best_effort() {
  local config_file="$1"
  local install_dir="$2"
  local py_bin=""

  if [[ ! -f "$config_file" ]]; then
    printf '127.0.0.1\n8765\n'
    return 0
  fi

  if python_is_311_plus "$install_dir/.venv/bin/python"; then
    py_bin="$install_dir/.venv/bin/python"
  elif command -v python3 >/dev/null 2>&1 && python_is_311_plus "$(command -v python3)"; then
    py_bin="$(command -v python3)"
  fi

  if [[ -n "$py_bin" ]]; then
    "$py_bin" - "$config_file" <<'PY' 2>/dev/null || printf '127.0.0.1\n8765\n'
import sys
import tomllib

with open(sys.argv[1], "rb") as f:
    data = tomllib.load(f)
host = data.get("host", "127.0.0.1")
port = data.get("port", 8765)
if not isinstance(host, str) or not host:
    host = "127.0.0.1"
if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
    port = 8765
print(host)
print(port)
PY
    return 0
  fi

  printf '127.0.0.1\n8765\n'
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
  local venv_python="$2"
  local serve_out=""
  local serve_rc=0
  local serve_status_out=""
  local ts_status_json=""
  local https_url=""

  info "Exposing $local_url over Tailscale HTTPS..."

  set +e
  serve_out="$(tailscale serve --bg "$local_url" </dev/null 2>&1)"
  serve_rc=$?
  set -e

  if [[ "$serve_rc" -ne 0 ]] && is_tailscale_operator_error "$serve_out"; then
    if ! grant_tailscale_operator; then
      exit 1
    fi
    set +e
    serve_out="$(tailscale serve --bg "$local_url" </dev/null 2>&1)"
    serve_rc=$?
    set -e
  fi

  if [[ "$serve_rc" -ne 0 ]]; then
    if is_tailscale_https_error "$serve_out"; then
      printf '%s\n' "$serve_out" >&2
      die "Tailscale HTTPS certificates (or Serve) are not enabled on your tailnet. Open https://login.tailscale.com/admin/dns, enable MagicDNS and HTTPS Certificates (and approve Serve if a link appeared above), then re-run this installer."
    fi
    printf '%s\n' "$serve_out" >&2
    die "tailscale serve failed (exit $serve_rc)."
  fi

  TAILSCALE_HTTPS_URL=""
  serve_status_out="$(tailscale serve status </dev/null 2>/dev/null || true)"
  if https_url="$(extract_serve_https_url "$serve_status_out" "$local_url")"; then
    :
  elif https_url="$(extract_serve_https_url "$serve_out" "$local_url")"; then
    :
  else
    ts_status_json="$(tailscale status --json </dev/null 2>/dev/null || true)"
    https_url="$(extract_dns_name_from_status_json "$venv_python" "$ts_status_json" || true)"
  fi

  TAILSCALE_HTTPS_URL="$https_url"
}

wait_for_health() {
  local local_url="$1"
  local timeout_sec="$2"
  local interval_sec="$3"
  local health_url="${local_url}/health"
  local deadline
  local health_body=""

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

    if systemctl --user is-failed --quiet "$SERVICE_NAME" </dev/null 2>/dev/null; then
      die "$SERVICE_NAME entered the failed state before becoming healthy. Inspect logs with: journalctl --user -u $SERVICE_NAME -n 50 --no-pager"
    fi

    if [[ "$(date +%s)" -ge "$deadline" ]]; then
      die "Timed out after ${timeout_sec}s waiting for $health_url. On first launch, the Whisper model download may still be running; check progress with: journalctl --user -u $SERVICE_NAME -f"
    fi

    sleep "$interval_sec"
  done
}

run_install() {
  local repo_url="${VOICEBRIDGE_REPO_URL:-$DEFAULT_REPO_URL}"
  local branch="${VOICEBRIDGE_BRANCH:-}"
  local install_dir="${VOICEBRIDGE_INSTALL_DIR:-$HOME/.local/share/voicebridge}"
  local config_dir="${VOICEBRIDGE_CONFIG_DIR:-$HOME/.config/voicebridge}"
  local systemd_dir="${VOICEBRIDGE_SYSTEMD_DIR:-$HOME/.config/systemd/user}"
  local health_timeout="${VOICEBRIDGE_HEALTH_TIMEOUT:-300}"
  local health_interval="${VOICEBRIDGE_HEALTH_INTERVAL:-2}"
  local venv_python="$install_dir/.venv/bin/python"
  local config_file="$config_dir/config.toml"

  check_platform_and_user
  check_install_prerequisites

  sync_repository "$repo_url" "$branch" "$install_dir"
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

  configure_tailscale_serve "$local_url" "$venv_python"
  local https_url="$TAILSCALE_HTTPS_URL"

  wait_for_health "$local_url" "$health_timeout" "$health_interval"

  printf '\n'
  printf 'VoiceBridge laptop receiver is ready.\n'
  printf '\n'

  local pair_bin="$install_dir/.venv/bin/voicebridge-pair"
  local -a pair_args=(--config "$config_file")
  if [[ -n "$https_url" ]]; then
    pair_args+=(--url "$https_url")
  fi

  if [[ -x "$pair_bin" ]]; then
    "$pair_bin" "${pair_args[@]}" </dev/null
  else
    "$venv_python" -m voicebridge.pair "${pair_args[@]}" </dev/null
  fi

  printf '\n'
  printf 'Config file : %s\n' "$config_file"
  printf 'Pair again  : %s\n' "$pair_bin"
  printf 'Manual token: %s --show-token\n' "$pair_bin"
  printf 'Service logs: journalctl --user -u %s -f\n' "$SERVICE_NAME"
  printf 'Upgrade     : re-run this installer (keeps your config.toml)\n'
  printf 'Uninstall   : curl -fsSL https://raw.githubusercontent.com/s10ege/voicebridge/main/install.sh | bash -s -- --uninstall\n'
}

run_uninstall() {
  local purge_config="$1"
  local install_dir="${VOICEBRIDGE_INSTALL_DIR:-$HOME/.local/share/voicebridge}"
  local config_dir="${VOICEBRIDGE_CONFIG_DIR:-$HOME/.config/voicebridge}"
  local systemd_dir="${VOICEBRIDGE_SYSTEMD_DIR:-$HOME/.config/systemd/user}"
  local config_file="$config_dir/config.toml"
  local unit_file="$systemd_dir/$SERVICE_NAME"

  check_platform_and_user

  local hp_lines
  hp_lines="$(read_host_port_best_effort "$config_file" "$install_dir")"
  local host="127.0.0.1"
  local port="8765"
  {
    IFS= read -r host
    IFS= read -r port
  } <<<"$hp_lines"
  local local_url
  local_url="$(format_local_url "$host" "$port")"

  if command -v systemctl >/dev/null 2>&1; then
    info "Stopping and disabling $SERVICE_NAME..."
    systemctl --user disable --now "$SERVICE_NAME" </dev/null >/dev/null 2>&1 || true
    if [[ -f "$unit_file" ]]; then
      rm -f "$unit_file"
      info "Removed $unit_file."
    fi
    systemctl --user daemon-reload </dev/null >/dev/null 2>&1 || true
  elif [[ -f "$unit_file" ]]; then
    rm -f "$unit_file"
    info "Removed $unit_file."
  fi

  if command -v tailscale >/dev/null 2>&1; then
    local serve_status_out=""
    local serve_port=""
    serve_status_out="$(tailscale serve status </dev/null 2>/dev/null || true)"
    if serve_port="$(extract_serve_port_for_target "$serve_status_out" "$local_url")"; then
      info "Removing Tailscale Serve route on HTTPS port $serve_port ($local_url)..."
      local off_out=""
      local off_rc=0
      set +e
      off_out="$(tailscale serve --https="$serve_port" off </dev/null 2>&1)"
      off_rc=$?
      set -e

      if [[ "$off_rc" -ne 0 ]] && is_tailscale_operator_error "$off_out"; then
        if grant_tailscale_operator; then
          set +e
          off_out="$(tailscale serve --https="$serve_port" off </dev/null 2>&1)"
          off_rc=$?
          set -e
        fi
      fi

      if [[ "$off_rc" -ne 0 ]]; then
        warn "Could not remove Tailscale Serve route automatically: ${off_out%%$'\n'*}"
        warn "Remove it manually with: tailscale serve --https=$serve_port off"
      fi
    else
      info "No Tailscale Serve route for $local_url found; leaving Tailscale Serve unchanged."
    fi
  fi

  if [[ -n "$install_dir" && "$install_dir" != "/" && "$install_dir" != "$HOME" && -d "$install_dir" ]]; then
    rm -rf "$install_dir"
    info "Removed $install_dir."
  fi

  if [[ "$purge_config" -eq 1 ]]; then
    if [[ -f "$config_file" ]]; then
      rm -f "$config_file"
      info "Removed $config_file."
    fi
    if [[ -d "$config_dir" ]]; then
      rmdir "$config_dir" 2>/dev/null || true
    fi
  else
    if [[ -f "$config_file" ]]; then
      info "Kept config at $config_file (re-run with --uninstall --purge-config to remove it)."
    fi
  fi

  info "VoiceBridge laptop receiver uninstalled."
}

main() {
  local mode="install"
  local purge_config=0

  while [[ "$#" -gt 0 ]]; do
    case "$1" in
      --uninstall)
        mode="uninstall"
        ;;
      --purge-config)
        purge_config=1
        ;;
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

  if [[ "$purge_config" -eq 1 && "$mode" != "uninstall" ]]; then
    die "--purge-config can only be used together with --uninstall."
  fi

  if [[ "$mode" == "uninstall" ]]; then
    run_uninstall "$purge_config"
  else
    run_install
  fi
}

main "$@"
