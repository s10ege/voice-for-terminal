#!/usr/bin/env bash
# /voice for terminal laptop receiver installer, upgrader and uninstaller (Linux and macOS).
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.sh | bash
#   bash ~/.local/share/voice-for-terminal/install.sh --uninstall [--purge]
#
# The macOS branch runs under the bash 3.2 that macOS ships: no associative arrays,
# mapfile, case-changing expansions, or expansions of possibly empty arrays.

set -euo pipefail

DEFAULT_REPO_URL="https://github.com/s10ege/voice-for-terminal.git"
INSTALL_SCRIPT_URL="https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.sh"
DEFAULT_ARCHIVE_URL="https://github.com/s10ege/voice-for-terminal/archive/refs/heads/main.tar.gz"
# uv is downloaded only when the Mac has none; the pinned version keeps installs repeatable.
UV_VERSION="0.12.22"
SERVICE_NAME="voice-for-terminal.service"
LAUNCH_LABEL="voice-for-terminal"
MACOS_MIN_MAJOR=13
MACOS_MAJOR=""
MODEL_DOWNLOAD_SIZE=""
TAILSCALE_SERVE_TIMEOUT=120
TAILSCALE_ENABLE_HINT="Open https://login.tailscale.com/admin/dns, enable MagicDNS and HTTPS Certificates (and approve Serve if Tailscale printed a link above), then re-run this installer."
TMP_CONFIG=""
TMP_DIR=""
TTY_INPUT=""
# Set while an update may have to be undone; see begin_update.
UPDATE_DIR=""
# Kept as a literal ~ in compositor configs; the compositor's shell expands it.
# shellcheck disable=SC2088
NOTIFY_COMMAND='~/.local/share/voice-for-terminal/.venv/bin/voice-for-terminal-notify'
KEYBIND_BEGIN='>>> voice-for-terminal Start-Dictation shortcut'
KEYBIND_END='<<< voice-for-terminal Start-Dictation shortcut'
# Ends the one line this installer adds to a shell start file, so that the uninstall finds it.
PATH_MARK='# voice-for-terminal: voice-qr command (managed by install.sh)'
# What to type to show the pairing code again, and a note to it; see install_pair_command.
PAIR_COMMAND=""
PAIR_NOTE=""

cleanup() {
  # A second Ctrl+C must not stop this halfway.
  trap '' HUP INT TERM
  undo_update
  if [[ -n "$TMP_CONFIG" && -e "$TMP_CONFIG" ]]; then
    rm -f "$TMP_CONFIG"
  fi
  if [[ -n "$TMP_DIR" && -d "$TMP_DIR" ]]; then
    rm -rf "$TMP_DIR"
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

# The virtualenv runs the Receiver from the source in the install directory, so new source
# without its new packages would not start. From here until finish_update, a run that ends for
# any reason puts back the source and the virtualenv from before. All it needs for that is in
# .previous-version, so after a run that was killed the next one does it first.
begin_update() {
  UPDATE_DIR="$1"
  undo_update
  trap - HUP INT TERM
  rm -rf "$1/.finished-update"
  UPDATE_DIR="$1"
}

finish_update() {
  local dir="$UPDATE_DIR"

  UPDATE_DIR=""
  if [[ -n "$dir" && -d "$dir/.previous-version" ]]; then
    # Renamed first, so a half-deleted copy is never put back.
    mv "$dir/.previous-version" "$dir/.finished-update"
    rm -rf "$dir/.finished-update"
  fi
}

undo_update() {
  local dir="$UPDATE_DIR"
  local previous="$UPDATE_DIR/.previous-version"
  local old_commit="" new_commit="" put_back=0

  UPDATE_DIR=""
  [[ -n "$dir" && -d "$previous" ]] || return 0

  if [[ -f "$previous/new-commit" ]]; then
    old_commit="$(cat "$previous/old-commit")"
    new_commit="$(cat "$previous/new-commit")"
  fi
  if [[ "$old_commit" != "$new_commit" && "$(git -C "$dir" rev-parse HEAD </dev/null)" == "$new_commit" ]]; then
    # Goes back the way git goes forward: what the user changed or staged stays as it is.
    git -C "$dir" update-index -q --refresh </dev/null >/dev/null || true
    if without_interrupts git -C "$dir" read-tree -m -u HEAD "$old_commit" \
      && git -C "$dir" update-ref -m "install.sh: undo update" HEAD "$old_commit" </dev/null; then
      put_back=1
    else
      warn "The update did not finish, and the version from before could not be put back. Run: git -C $dir reset --keep $old_commit"
    fi
  fi
  if [[ -d "$previous/source" && -n "$(ls -A "$previous/source")" ]]; then
    if [[ -e "$previous/source-is-out" ]]; then
      mkdir -p "$previous/unfinished"
      move_source "$dir" "$previous/unfinished"
      rm -f "$previous/source-is-out"
    fi
    move_source "$previous/source" "$dir"
    put_back=1
  fi
  if [[ -e "$previous/.venv" || -L "$previous/.venv" ]]; then
    rm -rf "$dir/.venv"
    mv "$previous/.venv" "$dir/.venv"
  fi
  rm -rf "$previous"
  if [[ "$put_back" -eq 1 ]]; then
    info "The update did not finish, so the version from before was put back. Re-run this installer to try again." >&2
  fi
}

# Runs a short command that Ctrl+C or a closed terminal must not stop halfway. Git handles
# those signals itself, so it gets a process group of its own, which they do not reach.
without_interrupts() {
  local result=0

  trap '' HUP INT TERM
  set -m
  "$@" </dev/null &
  wait "$!" || result=$?
  set +m
  # Inside undo_update the run is ending anyway, and it has to finish first.
  if [[ -n "$UPDATE_DIR" ]]; then
    trap - HUP INT TERM
  fi
  return "$result"
}

# Moves a virtualenv that has to be made anew out of the way.
set_aside_venv() {
  local install_dir="$1"

  if [[ -e "$install_dir/.venv" || -L "$install_dir/.venv" ]]; then
    mkdir -p "$install_dir/.previous-version"
    if [[ -e "$install_dir/.previous-version/.venv" || -L "$install_dir/.previous-version/.venv" ]]; then
      rm -rf "$install_dir/.venv"
    else
      mv "$install_dir/.venv" "$install_dir/.previous-version/.venv"
    fi
  fi
}

# Runs the given install command and checks that the packages load. A virtualenv from before
# this run in which either fails is made anew once.
ensure_receiver_packages() {
  local install_dir="$1"
  local venv_created="$2"
  local install_function="$3"
  local failure="$4"
  shift 4

  # uv and pip catch Ctrl+C and exit with an ordinary error code, so the script notes it itself.
  trap 'exit 130' INT
  if "$@" </dev/null; then
    # MLX is not in this list: without it the Receiver uses the CPU engine.
    if "$install_dir/.venv/bin/python" -c 'import voice_for_terminal.server, voice_for_terminal.pair, faster_whisper, onnxruntime' </dev/null; then
      trap - INT
      return 0
    fi
    failure="The Receiver's packages could not be loaded in the new Python environment. Check the output above and re-run."
  fi
  trap - INT
  if [[ "$venv_created" -eq 1 ]]; then
    die "$failure"
  fi
  info "The Receiver's packages could not be installed or loaded; creating its Python environment anew..."
  set_aside_venv "$install_dir"
  "$install_function" "$install_dir"
}

# Keeps a copy of a working virtualenv, because installing packages changes it in place.
# Links (Linux) and clones (macOS) make that quick and need almost no space.
copy_venv() {
  local venv_dir="$1/.venv"
  local previous="$1/.previous-version"
  local quick=-al

  if [[ "$(uname -s)" == "Darwin" ]]; then
    quick=-Rpc
  fi
  mkdir -p "$previous"
  if ! cp "$quick" "$venv_dir" "$previous/venv-copy" 2>/dev/null; then
    rm -rf "$previous/venv-copy"
    cp -Rp "$venv_dir" "$previous/venv-copy"
  fi
  mv "$previous/venv-copy" "$previous/.venv"
}

usage() {
  cat <<'EOF'
/voice for terminal laptop receiver installer (Linux, and macOS 13 or newer)

Usage:
  install.sh [OPTIONS]

With no options it installs the Receiver, or upgrades it in place and keeps your
config, bearer token and certificate.

Options:
  --uninstall      Stop and remove the Receiver service (systemd user unit on Linux,
                   LaunchAgent on macOS), remove its Tailscale Serve route when that
                   route still points at this Receiver, and remove the voice-qr
                   command and the install directory
                   (~/.local/share/voice-for-terminal). Keeps
                   ~/.config/voice-for-terminal (config, certificate, bearer token),
                   so installing again needs no new Pairing.
  --purge          Only with --uninstall: also remove everything else the Receiver
                   owns - that config, certificate and bearer token, and on macOS its
                   logs and speech model cache, on Linux its benchmark data and the
                   Start-Dictation keybind this installer added. The shared Hugging
                   Face cache, which holds the speech model on Linux, is kept.
  -h, --help       Show this help message.

Examples:
  install.sh --uninstall
  install.sh --uninstall --purge

Environment overrides:
  VOICE_FOR_TERMINAL_REPO_URL         Git repository URL on Linux (default: https://github.com/s10ege/voice-for-terminal.git)
  VOICE_FOR_TERMINAL_ARCHIVE_URL      Source tarball URL on macOS, which needs no git (default: the main branch)
  VOICE_FOR_TERMINAL_HEALTH_TIMEOUT   Seconds to wait for /health (default: 300)
  VOICE_FOR_TERMINAL_HEALTH_INTERVAL  Seconds between /health checks (default: 2)
EOF
}

check_user() {
  if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
    die "Run this installer as your normal user, not root. It installs into ~/.local/share/voice-for-terminal and a per-user login service, and prompts with sudo only if needed."
  fi
}

# Makes a run work the same from any folder: it continues in the home folder, and Python loads
# only its own modules. Relative paths from the user still count from the folder they are in.
work_from_home_folder() {
  local name repo_url="${VOICE_FOR_TERMINAL_REPO_URL:-}"
  local paths path separator normalized

  if [[ -z "${HOME:-}" ]]; then
    die "HOME is not set."
  fi
  for name in HOME TMPDIR HF_HOME HF_HUB_CACHE UV_CACHE_DIR PIP_CACHE_DIR; do
    if [[ -n "${!name:-}" && "${!name}" != [/~]* ]]; then
      export "$name=$PWD/${!name}"
    fi
  done
  # These can also hold something other than a path, such as a URL.
  for name in UV_CONFIG_FILE PIP_CONFIG_FILE PIP_CERT \
    SSL_CERT_FILE REQUESTS_CA_BUNDLE CURL_CA_BUNDLE GIT_SSL_CAINFO; do
    if [[ -n "${!name:-}" && "${!name}" != /* && -e "${!name}" ]]; then
      export "$name=$PWD/${!name}"
    fi
  done
  for name in UV_FIND_LINKS PIP_FIND_LINKS SSL_CERT_DIR; do
    paths="${!name:-}"
    [[ -n "$paths" ]] || continue
    case "$name" in
      UV_FIND_LINKS) separator=',' ;;
      PIP_FIND_LINKS)
        separator=' '
        paths="${paths//$'\t'/ }"
        paths="${paths//$'\n'/ }"
        ;;
      SSL_CERT_DIR) separator=':' ;;
    esac
    normalized=""
    while :; do
      path="${paths%%"$separator"*}"
      if [[ -n "$path" && "$path" != /* && "$path" != *://* && -e "$path" ]]; then
        path="$PWD/$path"
      fi
      normalized="$normalized$path"
      [[ "$paths" == *"$separator"* ]] || break
      normalized="$normalized$separator"
      paths="${paths#*"$separator"}"
    done
    export "$name=$normalized"
  done
  # Like git, take it for a folder only when there is one (git also adds .git to the name).
  if [[ -n "$repo_url" && "$repo_url" != /* ]] && [[ -e "$repo_url" || -e "$repo_url.git" ]]; then
    VOICE_FOR_TERMINAL_REPO_URL="$PWD/$repo_url"
  fi
  cd "$HOME" || die "Cannot open your home folder $HOME."
  export PYTHONSAFEPATH=1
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
  local current_user answer=""
  current_user="${USER:-$(id -un)}"

  info "Tailscale requires operator permission for '$current_user' to manage 'tailscale serve' without root."

  if ! command -v sudo >/dev/null 2>&1; then
    warn "sudo is not installed. Run as root: tailscale set --operator=$current_user"
    return 1
  fi

  info "With it, '$current_user' may from then on manage Tailscale on this computer without sudo. You can take it back with: sudo tailscale set --operator=\"\""
  find_terminal
  if [[ -n "$TTY_INPUT" ]]; then
    printf 'Allow this account to manage Tailscale without sudo? [y/N]: '
    IFS= read -r answer <"$TTY_INPUT" || answer=""
  else
    info "There is no terminal to ask on, so nothing was changed."
  fi
  case "$answer" in
    y|Y|yes|Yes|YES) ;;
    *)
      info "To allow it yourself, run: sudo tailscale set --operator=$current_user"
      return 1
      ;;
  esac

  if ( exec </dev/null; sudo -n true >/dev/null 2>&1 ) || ( : </dev/tty ) 2>/dev/null; then
    if ! ( exec </dev/null; sudo tailscale set --operator="$current_user" ); then
      warn "That did not work. Run it yourself: sudo tailscale set --operator=$current_user"
      return 1
    fi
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
    begin_update "$install_dir"
    git -C "$install_dir" fetch </dev/null \
      || die "Could not download the update for $install_dir. Check your connection and re-run."
    mkdir "$install_dir/.previous-version"
    git -C "$install_dir" rev-parse HEAD </dev/null >"$install_dir/.previous-version/old-commit"
    if ! git -C "$install_dir" rev-parse '@{upstream}' </dev/null >"$install_dir/.previous-version/new-commit" \
      || ! without_interrupts git -C "$install_dir" -c merge.autoStash=false merge --ff-only '@{upstream}'; then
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
  # It gets its name only when it is complete, so what a killed run left is never taken for an install.
  rm -rf "$install_dir.download"
  git clone "$repo_url" "$install_dir.download" </dev/null
  mv "$install_dir.download" "$install_dir"
}

install_python_package() {
  local install_dir="$1"
  local venv_dir="$install_dir/.venv"
  local venv_python="$venv_dir/bin/python"
  local use_uv=0
  local install_spec=""
  local venv_created=0
  local failure="Could not install the Receiver's packages. Check the output above and re-run."

  if command -v uv >/dev/null 2>&1; then
    use_uv=1
  fi

  # Without uv the packages need pip, which is missing when the virtualenv was only half made
  # or when the system's Python moved to a newer version.
  if ! python_is_311_plus "$venv_python" \
    || { [[ "$use_uv" -eq 0 ]] && ! "$venv_python" -m pip --version </dev/null >/dev/null 2>&1; }; then
    set_aside_venv "$install_dir"
    venv_created=1
    info "Creating Python virtualenv in $venv_dir..."
    if [[ "$use_uv" -eq 1 ]]; then
      # Some systems, such as Fedora, tell uv not to download a Python by itself.
      UV_PYTHON_DOWNLOADS="${UV_PYTHON_DOWNLOADS:-automatic}" uv venv --python 3.12 "$venv_dir" </dev/null
    else
      if ! python3 -m venv "$venv_dir" </dev/null; then
        die "Failed to create virtualenv with python3 -m venv. Install your distro's python3-venv package or install uv (https://docs.astral.sh/uv/)."
      fi
    fi
  else
    copy_venv "$install_dir"
  fi

  if has_nvidia_driver; then
    install_spec="$install_dir/laptop[cuda]"
    info "NVIDIA driver detected; installing receiver with CUDA support..."
  else
    install_spec="$install_dir/laptop"
    info "No NVIDIA driver detected; installing CPU-only receiver..."
  fi

  if [[ "$use_uv" -eq 1 ]]; then
    set -- uv pip install --python "$venv_python" -e "$install_spec"
  else
    set -- "$venv_python" -m pip install -e "$install_spec"
    failure="Could not install the Receiver's packages. If pip says \"no matching distribution\" above, some package is not ready for this computer's $("$venv_python" --version </dev/null) yet: install uv (https://docs.astral.sh/uv/), which gets Python 3.12 for the Receiver, and re-run. Otherwise check your connection and re-run."
  fi
  ensure_receiver_packages "$install_dir" "$venv_created" install_python_package "$failure" "$@"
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
  # The Receiver is on this computer, so never ask a proxy for it.
  health_body="$(curl -fsS --noproxy '*' --max-time 2 "$1" </dev/null 2>/dev/null || true)"
  grep -Eq '"ok"[[:space:]]*:[[:space:]]*true' <<<"$health_body"
}

# Prints a systemd Environment= line for each of the named variables that is set.
systemd_environment() {
  local name value

  for name in "$@"; do
    value="${!name:-}"
    # The model download fails with a SOCKS proxy, also when an HTTP proxy is set beside it.
    [[ -n "$value" && "$value" != *$'\n'* && "$value" != socks* ]] || continue
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    printf 'Environment="%s=%s"\n' "$name" "${value//%/%%}"
  done
}

# Prints where the proxy settings for the service are: in memory only, until the next logout, because
# they can hold a password. Only the first start needs them, to download the speech model.
service_proxy_file() {
  if [[ -n "${XDG_RUNTIME_DIR:-}" ]]; then
    printf '%s\n' "$XDG_RUNTIME_DIR/systemd/user/$SERVICE_NAME.d/voice-for-terminal-proxy.conf"
  fi
}

# Gives the service this shell's folder for speech models and its proxy, which systemd does not know.
write_service_environment() {
  local unit_dst="$1"
  local models proxy proxy_file

  models="$(systemd_environment HF_HOME HF_HUB_CACHE)"
  if [[ -n "$models" ]]; then
    printf '\n[Service]\n%s\n' "$models" >>"$unit_dst"
  fi

  proxy_file="$(service_proxy_file)"
  [[ -n "$proxy_file" ]] || return 0
  rm -f "$proxy_file"
  if [[ -n "${http_proxy:-}${https_proxy:-}${all_proxy:-}${HTTP_PROXY:-}${HTTPS_PROXY:-}${ALL_PROXY:-}" ]]; then
    proxy="$(systemd_environment http_proxy https_proxy all_proxy no_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY \
      SSL_CERT_FILE SSL_CERT_DIR REQUESTS_CA_BUNDLE CURL_CA_BUNDLE)"
    mkdir -p "$(dirname "$proxy_file")"
    (
      umask 077
      printf '[Service]\n%s\n' "$proxy" >"$proxy_file"
    )
  fi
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
  write_service_environment "$unit_dst"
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
  if [[ "$(systemctl --user is-active graphical-session.target </dev/null 2>/dev/null || true)" == "inactive" ]]; then
    warn "Your desktop does not start graphical-session.target, so nothing starts the Receiver at your next login unless your desktop's autostart already does."
    warn "If it does not, add this command to it (exec in Sway, exec-once in Hyprland): systemctl --user import-environment WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE && systemctl --user restart $SERVICE_NAME"
  fi
}

# Runs `tailscale serve`, which can wait without an end for the user to enable Serve in a browser.
# Exits with 124 when it had to be stopped. macOS has no `timeout` command.
start_tailscale_serve() {
  local python_bin="$1"
  local local_url="$2"

  "$python_bin" - "$local_url" "$TAILSCALE_SERVE_TIMEOUT" <<'PY'
import os
import signal
import subprocess
import sys

# A process group of its own, because `tailscale` can be a script that starts the real program.
serve = subprocess.Popen(
    ["tailscale", "serve", "--bg", sys.argv[1]],
    stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT, start_new_session=True,
)


def stop(signum, _frame):
    os.killpg(serve.pid, signal.SIGKILL)
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    if signal.getsignal(signum) != signal.SIG_IGN:  # nohup ignores SIGHUP.
        signal.signal(signum, stop)
try:
    sys.exit(serve.wait(timeout=float(sys.argv[2])))
except subprocess.TimeoutExpired:
    os.killpg(serve.pid, signal.SIGKILL)
    sys.exit(124)
PY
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

  info "Exposing $local_url over Tailscale HTTPS. If Tailscale prints a link, open it now: after $((TAILSCALE_SERVE_TIMEOUT / 60)) minutes the installer goes on without Tailscale..."

  for attempt in 1 2; do
    if ! root_state="$(check_tailscale_root "$python_bin" "$local_url")"; then
      exit 1
    fi
    if [[ "$root_state" == "existing" ]]; then
      return 0
    fi

    set +e
    serve_out="$(start_tailscale_serve "$python_bin" "$local_url" 2>&1 | tee_to_stderr)"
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

  if [[ "$serve_rc" -eq 124 ]]; then
    die "Tailscale was still waiting after $((TAILSCALE_SERVE_TIMEOUT / 60)) minutes. $TAILSCALE_ENABLE_HINT"
  fi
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
  local retry_command="$3"

  info "Timing the sample Clip to estimate how long a Dictation takes to become a Transcript here..."
  if ! "$speed_bin" --config "$config_file" </dev/null; then
    warn "Could not measure the expected speed. Try again later with: $retry_command"
  fi
}

# Sets the Receiver up behind Tailscale Serve when Tailscale is installed and signed in.
# Succeeds only when Tailscale routes HTTPS to the Receiver.
try_tailscale_serve() {
  local local_url="$1"
  local python_bin="$2"
  local config_file="$3"

  if ! tailscale_is_ready; then
    info "Tailscale is not installed or not signed in; skipping it (optional, see the end of this output)."
    return 1
  fi

  if ! ( configure_tailscale_serve "$local_url" "$python_bin" ); then
    warn "Tailscale was not set up, so pairing covers your local Wi-Fi only. Fix the problem above and re-run this installer to add it."
    return 1
  fi

  if ! tailscale_routes_to_receiver "$python_bin" "$config_file"; then
    warn "Tailscale Serve is not routing HTTPS to $local_url, so pairing covers your local Wi-Fi only. If tailscale serve status shows separate /health or /dictate handlers, remove them. $TAILSCALE_ENABLE_HINT"
    return 1
  fi
  return 0
}

print_tailscale_footer() {
  if [[ "$1" -eq 1 ]]; then
    printf 'Tailscale is set up too, so dictation also works away from this Wi-Fi.\n'
  else
    printf 'Optional: to dictate away from this Wi-Fi, or on a network that blocks devices from\n'
    printf 'reaching each other, install Tailscale on this computer and your iPhone, sign in, and\n'
    printf 're-run this installer.\n'
  fi
}

run_install_linux() {
  local repo_url="${VOICE_FOR_TERMINAL_REPO_URL:-$DEFAULT_REPO_URL}"
  local install_dir="$HOME/.local/share/voice-for-terminal"
  local config_dir="$HOME/.config/voice-for-terminal"
  local systemd_dir="$HOME/.config/systemd/user"
  local health_timeout="${VOICE_FOR_TERMINAL_HEALTH_TIMEOUT:-300}"
  local health_interval="${VOICE_FOR_TERMINAL_HEALTH_INTERVAL:-2}"
  local venv_python="$install_dir/.venv/bin/python"
  local config_file="$config_dir/config.toml"

  check_user
  check_install_prerequisites

  sync_repository "$repo_url" "$install_dir"
  install_python_package "$install_dir"
  finish_update
  ensure_config "$install_dir" "$config_dir" "$venv_python"

  local local_url
  if ! local_url="$(read_local_url "$venv_python" "$config_file")"; then
    exit 1
  fi

  # Before the service starts, so the installer and the receiver never both create it.
  ensure_certificate "$venv_python" "$config_file"

  local layout
  layout="$("$venv_python" -m voice_for_terminal.linux_shortcut layout </dev/null || true)"
  choose_start_dictation_shortcut "$venv_python" "$config_file" voice_for_terminal.linux_shortcut \
    "${layout:+Keyboard layout: $layout. These shortcuts work on it.}"
  wire_start_dictation_keybind "$venv_python" "$config_file"

  local pair_bin="$install_dir/.venv/bin/voice-for-terminal-pair"
  install_pair_command "$pair_bin"

  install_systemd_service "$install_dir" "$systemd_dir" "$local_url"

  open_firewall_for_local_network "$venv_python" "$config_file"

  local tailscale_serving=0
  if try_tailscale_serve "$local_url" "$venv_python" "$config_file"; then
    tailscale_serving=1
  fi

  wait_for_health "$local_url" "$health_timeout" "$health_interval" "$pair_bin"

  local speed_bin="$install_dir/.venv/bin/voice-for-terminal-speed"
  show_expected_speed "$speed_bin" "$config_file" "$speed_bin"

  printf '\n'
  if ! "$pair_bin" --config "$config_file" </dev/null; then
    die "Could not show the pairing QR code. Check the error above."
  fi

  printf '\n'
  printf '/voice for terminal laptop receiver is ready.\n'
  printf '\n'
  printf 'Config file : %s\n' "$config_file"
  printf 'Pair again  : %s%s\n' "$PAIR_COMMAND" "$PAIR_NOTE"
  printf 'Manual token: %s --show-token\n' "$PAIR_COMMAND"
  printf 'Service logs: journalctl --user -u %s -f\n' "$SERVICE_NAME"
  printf 'Upgrade     : re-run this installer (keeps your config.toml)\n'
  print_uninstall_commands "$install_dir"
  printf '\n'
  printf 'Dictate with your iPhone on the same Wi-Fi as this computer. Nothing else to install.\n'
  print_tailscale_footer "$tailscale_serving"
}

# --- macOS --------------------------------------------------------------------------------

# Refuses macOS older than 13 and anything that cannot run a per-user LaunchAgent.
check_macos_prerequisites() {
  local version major

  version="$(sw_vers -productVersion </dev/null 2>/dev/null || true)"
  major="${version%%.*}"
  if ! [[ "$major" =~ ^[0-9]+$ ]]; then
    die "Could not read the macOS version (sw_vers printed '$version')."
  fi
  if [[ "$major" -lt "$MACOS_MIN_MAJOR" ]]; then
    die "macOS $MACOS_MIN_MAJOR (Ventura) or newer is required (detected: macOS $version). Nothing was installed."
  fi
  MACOS_MAJOR="$major"

  local -a failures=()
  local tool
  for tool in curl tar launchctl; do
    if ! command -v "$tool" >/dev/null 2>&1; then
      failures+=("$tool is not installed, but macOS ships it. Check your PATH.")
    fi
  done
  if [[ "${#failures[@]}" -eq 0 ]] && ! launchctl print "gui/$(id -u)" </dev/null >/dev/null 2>&1; then
    failures+=("No graphical login session found (launchctl cannot reach gui/$(id -u)). Run this installer in Terminal on the Mac itself, not over SSH.")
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

# The Tailscale app keeps its command line tool inside the app bundle.
use_tailscale_app_cli() {
  if ! command -v tailscale >/dev/null 2>&1 && [[ -x /Applications/Tailscale.app/Contents/MacOS/Tailscale ]]; then
    PATH="$PATH:/Applications/Tailscale.app/Contents/MacOS"
  fi
}

# The macOS installer never creates a git checkout, so one here belongs to the user.
require_macos_install_dir() {
  local install_dir="$1"

  if [[ -e "$install_dir/.git" ]]; then
    die "$install_dir is a git checkout, not an install made by this installer, so nothing was removed. Move it elsewhere, or delete it yourself, then re-run."
  fi
  if [[ ! -f "$install_dir/laptop/pyproject.toml" && ! -d "$install_dir/.venv" && ! -d "$install_dir/runtime" \
    && ! -d "$install_dir/.previous-version" ]]; then
    die "$install_dir does not look like a /voice for terminal install, so nothing was removed. Move your own files out of it, or delete it yourself, then re-run."
  fi
}

# Moves every source entry, which is all but .venv, runtime and what an update keeps.
move_source() {
  local from="$1"
  local to="$2"
  local entry

  for entry in "$from"/* "$from"/.[!.]*; do
    [[ -e "$entry" ]] || continue
    case "${entry##*/}" in
      .venv|runtime|.previous-version|.finished-update) continue ;;
    esac
    mv "$entry" "$to/"
  done
}

# Downloads the source as a tarball so a Mac with no git (and so no Xcode tools) can install.
# Replaces the source tree but keeps .venv and runtime, which hold the private Python.
sync_source_archive() {
  local archive_url="$1"
  local install_dir="$2"

  if [[ -e "$install_dir" && -n "$(ls -A "$install_dir")" ]]; then
    require_macos_install_dir "$install_dir"
  fi
  begin_update "$install_dir"

  TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/voice-for-terminal-src.XXXXXX")"
  info "Downloading /voice for terminal source..."
  curl -fsSL "$archive_url" -o "$TMP_DIR/source.tar.gz" </dev/null \
    || die "Could not download $archive_url. Check your connection and re-run."
  mkdir "$TMP_DIR/source"
  tar -xzf "$TMP_DIR/source.tar.gz" -C "$TMP_DIR/source" --strip-components=1 \
    || die "Could not unpack the downloaded source from $archive_url."
  [[ -f "$TMP_DIR/source/laptop/pyproject.toml" ]] \
    || die "$archive_url is not a /voice for terminal source archive."

  # The private Python's folder comes first, because it marks the folder as an install when this run is stopped.
  mkdir -p "$install_dir/runtime"
  mkdir "$install_dir/.previous-version" "$install_dir/.previous-version/source"
  move_source "$install_dir" "$install_dir/.previous-version/source"
  touch "$install_dir/.previous-version/source-is-out"
  move_source "$TMP_DIR/source" "$install_dir"
}

# Prints the uv to use. An installed uv is reused; otherwise a pinned one goes into the
# Receiver's own runtime directory, with no change to the shell profile.
ensure_uv() {
  local install_dir="$1"
  local private_dir="$install_dir/runtime/uv"

  if command -v uv >/dev/null 2>&1; then
    command -v uv
    return 0
  fi
  if [[ ! -x "$private_dir/uv" ]]; then
    info "Installing uv $UV_VERSION into $private_dir..." >&2
    mkdir -p "$private_dir"
    curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" </dev/null \
      | UV_UNMANAGED_INSTALL="$private_dir" sh >&2 \
      || die "Could not install uv. Check your connection and re-run."
  fi
  [[ -x "$private_dir/uv" ]] || die "uv was not installed into $private_dir."
  printf '%s\n' "$private_dir/uv"
}

# The private Python 3.12 and virtualenv live under the install directory. An existing
# virtualenv is kept, so a routine upgrade never swaps the Python that Accessibility trusts.
install_python_package_macos() {
  local install_dir="$1"
  local venv_dir="$install_dir/.venv"
  local venv_python="$venv_dir/bin/python"
  local uv_bin
  local venv_created=0

  uv_bin="$(ensure_uv "$install_dir")"
  export UV_PYTHON_INSTALL_DIR="$install_dir/runtime/python"
  export UV_CACHE_DIR="$install_dir/runtime/cache"

  if [[ -x "$venv_python" ]] \
    && "$venv_python" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) else 1)' </dev/null >/dev/null 2>&1; then
    info "Keeping the private Python 3.12 runtime in $venv_dir."
    copy_venv "$install_dir"
  else
    info "Creating the private Python 3.12 runtime and virtualenv in $venv_dir..."
    # uv calls install_name_tool, which macOS answers with that window when it has no such tools.
    if ! xcode-select -p </dev/null >/dev/null 2>&1; then
      info "If macOS offers to install developer tools, choose Cancel: the Receiver does not need them."
    fi
    set_aside_venv "$install_dir"
    venv_created=1
    UV_PYTHON_PREFERENCE=only-managed "$uv_bin" venv --python 3.12 "$venv_dir" </dev/null
  fi

  info "Installing the Receiver..."
  # Newest versions can lack a wheel for Intel or macOS 13, and building one needs compilers.
  # uv still installs the Receiver itself from its folder: the option does not cover -e.
  ensure_receiver_packages "$install_dir" "$venv_created" install_python_package_macos \
    "Could not install the Receiver's packages. If uv says above that it found no solution, some package has no ready-made version for this Mac, and this installer never builds packages from source. Otherwise check your connection and re-run." \
    "$uv_bin" pip install --python "$venv_python" --only-binary :all: -e "$install_dir/laptop"
}

xml_escape() {
  printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'
}

write_launch_agent_plist() {
  local plist="$1"
  local venv_python="$2"
  local log_file="$3"
  local hf_home="$4"
  local config_file="$5"
  local tmp_plist

  mkdir -p "$(dirname "$plist")" "$(dirname "$log_file")"
  tmp_plist="$(mktemp "$plist.tmp.XXXXXX")"
  # The interpreter is started directly (not through the console script), so the process
  # macOS sees, and the Accessibility entry belongs to, is the private Python itself.
  cat >"$tmp_plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LAUNCH_LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml_escape "$venv_python")</string>
    <string>-m</string>
    <string>voice_for_terminal.server</string>
    <string>--config</string>
    <string>$(xml_escape "$config_file")</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key>
    <false/>
  </dict>
  <key>ThrottleInterval</key>
  <integer>3</integer>
  <key>LimitLoadToSessionType</key>
  <string>Aqua</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
    <key>HF_HOME</key>
    <string>$(xml_escape "$hf_home")</string>
    <key>HF_HUB_CACHE</key>
    <string>$(xml_escape "$hf_home/hub")</string>
  </dict>
  <key>StandardOutPath</key>
  <string>$(xml_escape "$log_file")</string>
  <key>StandardErrorPath</key>
  <string>$(xml_escape "$log_file")</string>
</dict>
</plist>
EOF
  chmod 644 "$tmp_plist"
  if command -v plutil >/dev/null 2>&1 && ! plutil -lint "$tmp_plist" </dev/null >/dev/null 2>&1; then
    rm -f "$tmp_plist"
    die "Generated an invalid LaunchAgent plist for $plist. Please report this."
  fi
  mv "$tmp_plist" "$plist"
}

explain_incoming_connections() {
  info "The first time your iPhone connects, macOS may ask whether python3 or python3.12 may accept incoming network connections."
  info "This is /voice for terminal: a private copy of Python that only it uses. Choose Allow once."
  info "Without it the Receiver cannot hear your iPhone. If you chose Deny, open System Settings > Network > Firewall > Options and allow incoming connections for the python3 or python3.12 listed there."
}

# From macOS 15 on, a LaunchAgent may announce itself on the local network only after a yes.
explain_local_network() {
  info "When the Receiver starts, macOS may ask whether python3 or python3.12 may find devices on your local network. Choose Allow: without it your iPhone cannot find this Mac on the Wi-Fi."
  info "If you chose Don't Allow, switch it on in System Settings > Privacy & Security > Local Network, then restart the Receiver: launchctl kickstart -k gui/$(id -u)/$LAUNCH_LABEL"
}

# Succeeds once launchd no longer knows the LaunchAgent, including when it was never loaded.
# launchd unloads in the background and gives a process up to 20 seconds to exit.
stop_launch_agent() {
  local target

  target="gui/$(id -u)/$LAUNCH_LABEL"
  launchctl bootout "$target" </dev/null >/dev/null 2>&1 || true
  for _ in {1..30}; do
    if ! launchctl print "$target" </dev/null >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  return 1
}

install_launch_agent() {
  local plist="$1"
  local venv_python="$2"
  local log_file="$3"
  local hf_home="$4"
  local health_url="$5/health"
  local config_file="$6"
  local domain attempt bootstrapped=0

  domain="gui/$(id -u)"

  info "Installing and starting the $LAUNCH_LABEL LaunchAgent..."
  write_launch_agent_plist "$plist" "$venv_python" "$log_file" "$hf_home" "$config_file"

  if ! stop_launch_agent; then
    die "The running $LAUNCH_LABEL LaunchAgent did not stop. Stop it with: launchctl bootout $domain/$LAUNCH_LABEL, then re-run this installer."
  fi
  if receiver_answers "$health_url"; then
    die "A stale Receiver still answers at $health_url after stopping the $LAUNCH_LABEL LaunchAgent, so the new one cannot use the port. Find it with: lsof -nP -iTCP -sTCP:LISTEN. Stop it, then re-run this installer."
  fi

  launchctl enable "$domain/$LAUNCH_LABEL" </dev/null >/dev/null 2>&1 || true
  for attempt in 1 2 3 4 5; do
    if launchctl bootstrap "$domain" "$plist" </dev/null; then
      bootstrapped=1
      break
    fi
    # launchd can take a moment to finish unloading the previous job.
    sleep "$attempt"
  done
  if [[ "$bootstrapped" -ne 1 ]]; then
    die "launchctl could not load $plist. Run this installer in Terminal on the Mac itself (not over SSH), then re-run it."
  fi
}

# Prints "key = value" fields of the LaunchAgent from launchctl print.
launch_agent_field() {
  local info_text="$1"
  local field="$2"

  sed -n "s/^[[:space:]]*$field = //p" <<<"$info_text" | head -n 1
}

# The LaunchAgent itself must be running before /health counts: a stale process on the
# port could answer while the new one crashed.
wait_for_health_macos() {
  local local_url="$1"
  local timeout_sec="$2"
  local interval_sec="$3"
  local log_file="$4"
  local pair_bin="$5"
  local health_url="${local_url}/health"
  local port="${local_url##*:}"
  local domain deadline agent_info state pid last_exit listeners

  if ! [[ "$timeout_sec" =~ ^[0-9]+$ ]]; then
    die "VOICE_FOR_TERMINAL_HEALTH_TIMEOUT must be a non-negative integer (got: $timeout_sec)."
  fi

  domain="gui/$(id -u)"
  info "Waiting for receiver at $health_url (first run downloads the Whisper model, $MODEL_DOWNLOAD_SIZE, and may take a few minutes)..."
  deadline=$(( $(date +%s) + timeout_sec ))

  while true; do
    agent_info="$(launchctl print "$domain/$LAUNCH_LABEL" </dev/null 2>/dev/null || true)"
    if [[ -z "$agent_info" ]]; then
      die "The $LAUNCH_LABEL LaunchAgent is not loaded. Inspect the log with: tail -n 50 $log_file"
    fi
    state="$(launch_agent_field "$agent_info" state)"
    pid="$(launch_agent_field "$agent_info" pid)"
    last_exit="$(launch_agent_field "$agent_info" "last exit code")"
    if [[ -n "$(launch_agent_field "$agent_info" "last terminating signal")" ]]; then
      last_exit="a signal"
    fi
    if [[ -n "$last_exit" && "$last_exit" != "(never exited)" ]]; then
      die "The $LAUNCH_LABEL LaunchAgent exited (last exit code $last_exit) before becoming healthy. A stale Receiver may still be holding the port (a health response from it does not mean this install worked); look for it with: lsof -nP -iTCP:$port -sTCP:LISTEN. Inspect the log with: tail -n 50 $log_file"
    fi

    if [[ "$state" == "running" && "$pid" =~ ^[0-9]+$ ]] && receiver_answers "$health_url"; then
      listeners=""
      if command -v lsof >/dev/null 2>&1; then
        listeners="$(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t </dev/null 2>/dev/null || true)"
      fi
      if [[ -n "$listeners" ]] && ! grep -qx "$pid" <<<"$listeners"; then
        die "Something other than the new $LAUNCH_LABEL LaunchAgent (pid $pid) is listening on port $port, so the health response does not prove this install worked. Stop it (find it with: lsof -nP -iTCP:$port -sTCP:LISTEN), then re-run this installer."
      fi
      info "Receiver is healthy ($health_url)."
      return 0
    fi

    if [[ "$(date +%s)" -ge "$deadline" ]]; then
      die "Timed out after ${timeout_sec}s waiting for $health_url. On first launch, the Whisper model download may still be running; check progress with: tail -f $log_file. When the receiver is up, pair your iPhone with: $pair_bin"
    fi

    sleep "$interval_sec"
  done
}

# macOS ties the Accessibility grant to the Receiver's own Python, so the installer names
# that file, asks once, and asks again only when the runtime path changed.
guide_accessibility() {
  local venv_python="$1"
  local runtime_dir="$2"
  local marker="$runtime_dir/accessibility-runtime"
  local target previous=""

  target="$("$venv_python" -c 'from voice_for_terminal.paste import _accessibility_target; print(_accessibility_target())' </dev/null)" \
    || die "Could not read the Receiver's Python path from $venv_python."
  if [[ -f "$marker" ]]; then
    previous="$(head -n 1 "$marker")"
  fi

  if [[ "$previous" == "$target" ]]; then
    info "Accessibility: the Receiver's Python is unchanged ($target), so your earlier choice still applies."
    return 0
  fi

  mkdir -p "$runtime_dir"
  printf '\n'
  if [[ -n "$previous" ]]; then
    info "The Receiver's private Python changed (it was $previous), and macOS ties Accessibility to that exact file."
    info "Switch the old entry off and the new one on to paste again."
  else
    info "Pasting needs Accessibility: macOS only lets a program press Cmd+V for you after you allow it."
  fi
  info "Open System Settings > Privacy & Security > Accessibility and switch on this Python (add it with + if it is not listed):"
  info "  $target"
  info "macOS calls it python3 or python3.12. This is /voice for terminal: a private copy that only it uses. Switch it on once."
  info "Pasting works as soon as it is on; nothing else changes."
  printf '%s\n' "$target" >"$marker"
  if [[ -t 1 ]]; then
    open "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility" </dev/null >/dev/null 2>&1 || true
  fi
}

# Sets TTY_INPUT to the terminal to ask on, also when the script itself is piped in
# (curl | bash); empty when there is none, so nothing ever blocks.
find_terminal() {
  TTY_INPUT=""
  if [[ -t 0 ]]; then
    TTY_INPUT=/dev/stdin
  elif [[ -t 1 ]] && { : </dev/tty; } 2>/dev/null; then
    TTY_INPUT=/dev/tty
  fi
}

config_value() {
  "$1" -c 'import sys; from voice_for_terminal.config import load_config; print(getattr(load_config(sys.argv[1]), sys.argv[2]).strip())' "$2" "$3" </dev/null
}

warn_if_no_ntfy_topic() {
  if [[ -z "$(config_value "$1" "$2" ntfy_topic_url || true)" ]]; then
    warn "The shortcut does nothing until ntfy_topic_url is set to your ntfy topic URL in $2, for example \"https://ntfy.sh/replace-with-unguessable-topic\" (subscribe to that topic in the ntfy app on your iPhone)."
  fi
}

# Offer a keyboard shortcut that sends the "speak now" notification. The choice is saved once in
# config.toml as `start_dictation_shortcut` (empty means none) and kept on every later run.
# $3 is the Python module that lists the choices, $4 describes the keyboard layout.
choose_start_dictation_shortcut() {
  local venv_python="$1"
  local config_file="$2"
  local module="$3"
  local layout_note="$4"
  local choices default answer chosen="" line value label
  local values=()

  if grep -Eq '^[[:space:]]*start_dictation_shortcut[[:space:]]*=' "$config_file"; then
    info "Start-Dictation shortcut: keeping the choice saved in $config_file."
    return 0
  fi
  if ! choices="$("$venv_python" -m "$module" choices </dev/null)" || [[ -z "$choices" ]]; then
    warn "Could not list Start-Dictation shortcuts, so none is set. Set start_dictation_shortcut in $config_file to add one."
    return 0
  fi
  default="${choices%%$'\t'*}"
  if [[ ! -w "$config_file" ]]; then
    warn "$config_file is not writable, so no Start-Dictation shortcut was saved. Add this line to it and re-run this installer: start_dictation_shortcut = \"$default\""
    return 0
  fi

  find_terminal
  if [[ -n "$TTY_INPUT" ]]; then
    printf '\n'
    info "Start a Dictation from this computer with a keyboard shortcut (it sends the 'speak now' notification)."
    [[ -n "$layout_note" ]] && info "$layout_note"
    while IFS= read -r line; do
      value="${line%%$'\t'*}"
      label="${line#*$'\t'}"
      values+=("$value")
      if [[ "$value" == "$default" ]]; then
        printf '  %d) %s  (default)\n' "${#values[@]}" "$label"
      else
        printf '  %d) %s\n' "${#values[@]}" "$label"
      fi
    done <<<"$choices"
    printf '  s) Skip - no shortcut\n'
    while [[ -z "$chosen" ]]; do
      printf 'Choose [Enter = default]: '
      if ! IFS= read -r answer <"$TTY_INPUT"; then
        answer=""
      fi
      case "$answer" in
        "") chosen="$default" ;;
        s|S) chosen="none" ;;
        *[!0-9]*) ;;
        *)
          if [[ "$((10#$answer))" -ge 1 && "$((10#$answer))" -le "${#values[@]}" ]]; then
            chosen="${values[$((10#$answer - 1))]}"
          fi
          ;;
      esac
    done
  else
    chosen="$default"
    info "Start-Dictation shortcut: no terminal to ask on, so using the default."
  fi

  if [[ "$chosen" == "none" ]]; then
    printf '\nstart_dictation_shortcut = ""\n' >>"$config_file"
    info "Start-Dictation shortcut: none. Set start_dictation_shortcut in $config_file to add one."
    return 0
  fi
  printf '\nstart_dictation_shortcut = "%s"\n' "$chosen" >>"$config_file"
  info "Start-Dictation shortcut: $chosen (saved in $config_file)."
}

# Succeeds when the file holds a complete managed keybind block.
has_keybind_block() {
  [[ -f "$1" ]] && grep -qF -- "$KEYBIND_BEGIN" "$1" && grep -qF -- "$KEYBIND_END" "$1"
}

# Replaces the managed block of a file with $2, or removes it when $2 is empty. Every other
# line is kept, and the file is written in place so a symlinked config stays a symlink.
rewrite_keybind_block() {
  local file="$1"
  local block="$2"

  TMP_CONFIG="$(mktemp)"
  BLOCK="$block" BEGIN_MARK="$KEYBIND_BEGIN" END_MARK="$KEYBIND_END" awk '
    !inside && index($0, ENVIRON["BEGIN_MARK"]) { inside = 1; held = $0; next }
    inside {
      held = held "\n" $0
      if (index($0, ENVIRON["END_MARK"])) {
        inside = 0
        if (ENVIRON["BLOCK"] != "") print ENVIRON["BLOCK"]
      }
      next
    }
    { print }
    END { if (inside) print held }
  ' "$file" >"$TMP_CONFIG"
  cat "$TMP_CONFIG" >"$file"
  rm -f "$TMP_CONFIG"
  TMP_CONFIG=""
}

remove_keybind_blocks() {
  local keybind_file
  for keybind_file in "$HOME/.config/hypr/bindings.lua" "$HOME/.config/hypr/hyprland.conf"; do
    if ! has_keybind_block "$keybind_file"; then
      continue
    elif [[ ! -w "$keybind_file" ]]; then
      warn "$keybind_file is not writable. Edit it to remove the voice-for-terminal Start-Dictation shortcut block."
    else
      rewrite_keybind_block "$keybind_file" ""
      info "Removed the Start-Dictation keybind from $keybind_file."
    fi
  done
}

is_hyprland_or_unknown_session() {
  if [[ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" || -z "${XDG_CURRENT_DESKTOP:-}" ]]; then
    return 0
  fi
  case ":${XDG_CURRENT_DESKTOP}:" in
    *:[Hh][Yy][Pp][Rr][Ll][Aa][Nn][Dd]:*) return 0 ;;
    *) return 1 ;;
  esac
}

# Puts the saved shortcut into Omarchy's or Hyprland's config, removes managed blocks when
# explicitly cleared, or says what to bind.
wire_start_dictation_keybind() {
  local venv_python="$1"
  local config_file="$2"
  local shortcut keys mods key label combo file="" comment="" line="" block answer=""

  shortcut="$("$venv_python" - "$config_file" <<'PY'
import pathlib, sys, tomllib
from voice_for_terminal.config import load_config

path = pathlib.Path(sys.argv[1]).expanduser()
cfg = load_config(path)
if "start_dictation_shortcut" not in tomllib.loads(path.read_text(encoding="utf-8")):
    sys.exit(3)
print(cfg.start_dictation_shortcut.strip())
PY
)" || return 0
  if [[ -z "$shortcut" ]]; then
    remove_keybind_blocks
    return 0
  fi
  if ! keys="$("$venv_python" -m voice_for_terminal.linux_shortcut keys "$shortcut" </dev/null)"; then
    warn "No keybind was set up. Fix start_dictation_shortcut in $config_file and re-run this installer."
    return 0
  fi
  IFS=$'\t' read -r mods key label <<<"$keys"
  combo="${mods// / + } + $key"

  if is_hyprland_or_unknown_session; then
    if command -v omarchy-clipboard-paste-text >/dev/null 2>&1 && [[ -f "$HOME/.config/hypr/bindings.lua" ]]; then
      file="$HOME/.config/hypr/bindings.lua"
      comment="--"
      line="o.bind(\"$combo\", \"/voice for terminal nudge\", \"$NOTIFY_COMMAND\")"
    elif [[ -f "$HOME/.config/hypr/hyprland.lua" ]]; then
      # Current Hyprland loads hyprland.lua and ignores a leftover hyprland.conf.
      info "Hyprland uses $HOME/.config/hypr/hyprland.lua, which this installer does not edit."
    elif [[ -f "$HOME/.config/hypr/hyprland.conf" ]]; then
      file="$HOME/.config/hypr/hyprland.conf"
      comment="#"
      line="bind = $mods, $key, exec, $NOTIFY_COMMAND"
    fi
  fi

  if [[ -n "$file" ]]; then
    block="$comment $KEYBIND_BEGIN (managed by install.sh) >>>"$'\n'"$line"$'\n'"$comment $KEYBIND_END <<<"
    if ! has_keybind_block "$file" &&
      grep -Eq '^[[:space:]]*(o\.(re)?bind|bind[a-z]*[[:space:]]*=).*voice-for-terminal-notify' "$file"; then
      info "$file already runs voice-for-terminal-notify from a binding of your own, so it was left alone."
    elif [[ ! -w "$file" ]]; then
      warn "$file is not writable, so the Start-Dictation keybind was not saved there."
      file=""
    elif has_keybind_block "$file"; then
      rewrite_keybind_block "$file" "$block"
      info "Start-Dictation keybind: $combo in $file."
    else
      find_terminal
      answer="n"
      if [[ -n "$TTY_INPUT" ]]; then
        printf 'Add the keybind %s to %s? [Y/n]: ' "$combo" "$file"
        IFS= read -r answer <"$TTY_INPUT" || answer="n"
      fi
      case "$answer" in
        ""|y|Y|yes|Yes)
          # Keep the block on its own lines when the file does not end with a newline.
          if [[ -n "$(tail -c 1 "$file")" ]]; then
            printf '\n' >>"$file"
          fi
          printf '%s\n' "$block" >>"$file"
          info "Start-Dictation keybind: added $combo to $file."
          ;;
        *) file="" ;;
      esac
    fi
  fi

  if [[ -z "$file" ]]; then
    info "To start a Dictation with a key press, bind $label in your compositor config to this command:"
    info "  $HOME${NOTIFY_COMMAND#\~}"
  fi
  warn_if_no_ntfy_topic "$venv_python" "$config_file"
}

shell_start_files() {
  local file

  case "${SHELL:-}" in
    */zsh) printf '%s\n' "${ZDOTDIR:-$HOME}/.zshrc" ;;
    */fish) printf '%s\n' "${XDG_CONFIG_HOME:-$HOME/.config}/fish/config.fish" ;;
    */bash)
      printf '%s\n' "$HOME/.bashrc"
      for file in "$HOME/.bash_profile" "$HOME/.bash_login" "$HOME/.profile"; do
        if [[ -e "$file" ]]; then
          printf '%s\n' "$file"
          return 0
        fi
      done
      printf '%s\n' "$HOME/.bash_profile"
      ;;
  esac
}

put_back_start_file() {
  local file="$1"

  # Written in place, so a symlinked file stays a symlink.
  if ! cat "$TMP_CONFIG" >"$file"; then
    warn "Could not write $file. Its content is kept in $TMP_CONFIG."
    TMP_CONFIG=""
    return 1
  fi
}

# Adds a line to a start file, on a line of its own when the file does not end with a newline.
add_start_line() {
  local file="$1"
  local line="$2"
  local status=1

  mkdir -p "$(dirname "$file")" || return 1
  TMP_CONFIG="$(mktemp)" || return 1
  if [[ ! -e "$file" ]] || cat "$file" >"$TMP_CONFIG"; then
    if [[ -s "$file" && -n "$(tail -c 1 "$file" | LC_ALL=C tr '\0' x)" ]]; then
      line=$'\n'"$line"
    fi
    if printf '%s\n' "$line" >>"$file"; then
      status=0
    elif [[ -e "$file" ]]; then
      put_back_start_file "$file" || true
    fi
  fi
  rm -f "$TMP_CONFIG"
  TMP_CONFIG=""
  return "$status"
}

# Puts voice-qr, a link to the pairing program, into ~/.local/bin and offers to add that folder
# to the PATH. Never fatal: when it cannot be done, PAIR_COMMAND is the long command.
install_pair_command() {
  local pair_bin="$1"
  local bin_dir="$HOME/.local/bin"
  local link="$bin_dir/voice-qr"
  local file line other foreign="" answer="n" files="" writable=1
  local missing=()

  PAIR_COMMAND="$(printf '%q' "$pair_bin")"
  if [[ -e "$link" || -L "$link" ]] && [[ "$(readlink "$link")" != "$pair_bin" ]]; then
    foreign="$link"
  fi
  while IFS= read -r other; do
    if [[ -n "$other" && ! "$other" -ef "$pair_bin" ]]; then
      foreign="$other"
    fi
  done <<<"$(type -aP voice-qr || true)"
  if [[ -n "$foreign" ]]; then
    warn "$foreign is not from this installer, so it was left alone. To show the pairing code again, run: $PAIR_COMMAND"
    return 0
  fi
  if [[ ! -L "$link" ]] && ! { mkdir -p "$bin_dir" && ln -s "$pair_bin" "$link"; }; then
    warn "Could not create $link. To show the pairing code again, run: $PAIR_COMMAND"
    return 0
  fi
  if [[ ":$PATH:" == *":$bin_dir:"* ]]; then
    PAIR_COMMAND="voice-qr"
    return 0
  fi

  # shellcheck disable=SC2016
  if [[ "${SHELL:-}" == */fish ]]; then
    line='set -gx PATH $PATH "$HOME/.local/bin"'
  else
    line='export PATH="$PATH:$HOME/.local/bin"'
  fi
  line="$line $PATH_MARK"
  while IFS= read -r file; do
    [[ -n "$file" ]] || continue
    files="${files:+$files and }$file"
    if ! grep -qsF -- "$PATH_MARK" "$file"; then
      missing+=("$file")
      if [[ -e "$file" && ! -w "$file" ]]; then
        writable=0
      fi
    fi
  done <<<"$(shell_start_files)"
  if [[ -z "$files" ]]; then
    info "To type voice-qr in any new terminal, add this line to the start file of your shell:"
    info "  $line"
    return 0
  fi
  if [[ "${#missing[@]}" -gt 0 ]]; then
    info "The command voice-qr shows the pairing code again. It is in $bin_dir, where your terminal does not look yet."
    if [[ "$writable" -eq 1 ]]; then
      find_terminal
      if [[ -n "$TTY_INPUT" ]]; then
        printf 'Add this folder to your PATH in %s? [Y/n]: ' "$files"
        IFS= read -r answer <"$TTY_INPUT" || answer="n"
      fi
    fi
    case "$answer" in
      ""|y|Y|yes|Yes)
        for file in "${missing[@]}"; do
          add_start_line "$file" "$line" || true
        done
        ;;
    esac
    for file in "${missing[@]}"; do
      if ! grep -qsF -- "$PATH_MARK" "$file"; then
        info "To type voice-qr in any new terminal, run this line once:"
        info "  printf '\\n%s\\n' '$line' >> $(printf '%q' "$file")"
        answer="n"
      fi
    done
    [[ "$answer" != "n" ]] || return 0
    info "Added $bin_dir to your PATH in $files."
  fi
  PAIR_COMMAND="voice-qr"
  PAIR_NOTE="   (in a new terminal)"
}

# Removes the voice-qr link and the PATH line, but only those of this installer.
remove_pair_command() {
  local pair_bin="$1"
  local link="$HOME/.local/bin/voice-qr"
  local file status

  if [[ -L "$link" && "$(readlink "$link")" == "$pair_bin" ]]; then
    rm -f "$link"
    info "Removed the command voice-qr."
  elif [[ -e "$link" || -L "$link" ]]; then
    info "Kept $link, which is not from this installer."
  fi
  for file in "${ZDOTDIR:-$HOME}/.zshrc" "$HOME/.bashrc" "$HOME/.bash_profile" "$HOME/.bash_login" \
    "$HOME/.profile" "${XDG_CONFIG_HOME:-$HOME/.config}/fish/config.fish"; do
    if ! grep -qsF -- "$PATH_MARK" "$file"; then
      continue
    elif [[ ! -w "$file" ]]; then
      warn "$file is not writable. Edit it to remove the line that ends with: $PATH_MARK"
    else
      status=0
      if TMP_CONFIG="$(mktemp)"; then
        LC_ALL=C grep -a -vF -- "$PATH_MARK" "$file" >"$TMP_CONFIG" || status=$?
      else
        status=2
      fi
      if [[ "$status" -gt 1 ]]; then
        warn "Could not change $file. Edit it to remove the line that ends with: $PATH_MARK"
      elif put_back_start_file "$file"; then
        info "Removed the voice-qr line from $file."
      fi
      rm -f "$TMP_CONFIG"
      TMP_CONFIG=""
    fi
  done
}

run_install_macos() {
  local archive_url="${VOICE_FOR_TERMINAL_ARCHIVE_URL:-$DEFAULT_ARCHIVE_URL}"
  local install_dir="$HOME/.local/share/voice-for-terminal"
  local config_dir="$HOME/.config/voice-for-terminal"
  local plist="$HOME/Library/LaunchAgents/$LAUNCH_LABEL.plist"
  local log_file="$HOME/Library/Logs/voice-for-terminal/receiver.log"
  local hf_home="$HOME/Library/Caches/voice-for-terminal/huggingface"
  local health_timeout="${VOICE_FOR_TERMINAL_HEALTH_TIMEOUT:-300}"
  local health_interval="${VOICE_FOR_TERMINAL_HEALTH_INTERVAL:-2}"
  local venv_python="$install_dir/.venv/bin/python"
  local config_file="$config_dir/config.toml"

  check_user
  check_macos_prerequisites

  if [[ "$(uname -m)" == "arm64" && "$MACOS_MAJOR" -ge 14 ]]; then
    MODEL_DOWNLOAD_SIZE="about 1.6 GB"
  else
    MODEL_DOWNLOAD_SIZE="about 0.5 GB"
  fi
  # The speed check here and the LaunchAgent share one model cache that only the Receiver owns.
  export HF_HOME="$hf_home"
  export HF_HUB_CACHE="$hf_home/hub"

  sync_source_archive "$archive_url" "$install_dir"
  install_python_package_macos "$install_dir"
  finish_update
  ensure_config "$install_dir" "$config_dir" "$venv_python"

  local local_url
  if ! local_url="$(read_local_url "$venv_python" "$config_file")"; then
    exit 1
  fi

  ensure_certificate "$venv_python" "$config_file"

  local layout saved=0
  layout="$(defaults read com.apple.HIToolbox AppleCurrentKeyboardLayoutInputSourceID 2>/dev/null </dev/null || true)"
  if grep -Eq '^[[:space:]]*start_dictation_shortcut[[:space:]]*=' "$config_file"; then
    saved=1
  fi
  choose_start_dictation_shortcut "$venv_python" "$config_file" voice_for_terminal.hotkey \
    "${layout:+Keyboard layout: ${layout##*.}. These shortcuts use letter keys that exist on it.}"
  if [[ "$saved" -eq 0 && -n "$(config_value "$venv_python" "$config_file" start_dictation_shortcut || true)" ]]; then
    warn_if_no_ntfy_topic "$venv_python" "$config_file"
  fi

  local pair_bin="$install_dir/.venv/bin/voice-for-terminal-pair"
  install_pair_command "$pair_bin"

  explain_incoming_connections
  if [[ "$MACOS_MAJOR" -ge 15 ]]; then
    explain_local_network
  fi
  install_launch_agent "$plist" "$venv_python" "$log_file" "$hf_home" "$local_url" "$config_file"

  use_tailscale_app_cli
  local tailscale_serving=0
  if try_tailscale_serve "$local_url" "$venv_python" "$config_file"; then
    tailscale_serving=1
  fi

  guide_accessibility "$venv_python" "$install_dir/runtime"

  wait_for_health_macos "$local_url" "$health_timeout" "$health_interval" "$log_file" "$pair_bin"

  local speed_bin="$install_dir/.venv/bin/voice-for-terminal-speed"
  show_expected_speed "$speed_bin" "$config_file" "HF_HOME=\"$HF_HOME\" HF_HUB_CACHE=\"$HF_HUB_CACHE\" $speed_bin"

  printf '\n'
  if ! "$pair_bin" --config "$config_file" </dev/null; then
    die "Could not show the pairing QR code. Check the error above."
  fi

  printf '\n'
  printf '/voice for terminal laptop receiver is ready.\n'
  printf '\n'
  printf 'Config file : %s\n' "$config_file"
  printf 'Pair again  : %s%s\n' "$PAIR_COMMAND" "$PAIR_NOTE"
  printf 'Manual token: %s --show-token\n' "$PAIR_COMMAND"
  printf 'Service logs: tail -f %s\n' "$log_file"
  printf 'Upgrade     : re-run this installer (keeps your config.toml, token and certificate)\n'
  print_uninstall_commands "$install_dir"
  printf '\n'
  printf 'Dictate with your iPhone on the same Wi-Fi as this computer. Nothing else to install.\n'
  print_tailscale_footer "$tailscale_serving"
}

run_install() {
  local os_name
  os_name="$(uname -s)"
  case "$os_name" in
    Linux) run_install_linux ;;
    Darwin) run_install_macos ;;
    *) die "/voice for terminal laptop receiver requires Linux or macOS (detected: $os_name)." ;;
  esac
}

# --- uninstall ----------------------------------------------------------------------------

print_uninstall_commands() {
  local install_dir="$1"

  printf 'Uninstall   : bash %s/install.sh --uninstall           (keeps your config, certificate and token)\n' "$install_dir"
  printf 'Full removal: bash %s/install.sh --uninstall --purge   (removes those too)\n' "$install_dir"
}

# Prints the full path a link points to, also when the link itself is relative.
link_target() {
  local target

  target="$(readlink "$1")"
  (
    cd -P "$(dirname "$1")"
    cd -P "$(dirname "$target")"
    printf '%s/%s\n' "${PWD%/}" "$(basename "$target")"
  )
}

# Removes the directory when the first argument is 1, otherwise reports that it was kept.
# Nothing behind a link is deleted, so the message names what a link pointed to.
remove_or_keep_dir() {
  local remove="$1"
  local dir="$2"
  local contents="$3"
  local target entry linked=""

  if [[ ! -e "$dir" ]]; then
    if [[ "$remove" -eq 1 && -L "$dir" ]]; then
      rm -f "$dir"
      info "Removed the link $dir. The folder it pointed to is not there."
    fi
    return 0
  fi
  if [[ "$remove" -eq 1 && -L "$dir" ]]; then
    target="$(cd -P "$dir" && pwd)"
    rm -f "$dir"
    warn "Removed only the link $dir. The folder behind it, $target, was kept. It still holds: $contents. Delete that folder yourself if you no longer need it."
  elif [[ "$remove" -eq 1 ]]; then
    for entry in "$dir"/* "$dir"/.[!.]*; do
      if [[ -L "$entry" && -e "$entry" ]]; then
        linked+="$entry was a link. What it points to was kept: $(link_target "$entry")"$'\n'
      fi
    done
    rm -rf "$dir"
    info "Removed $dir ($contents)."
    while IFS= read -r entry; do
      [[ -z "$entry" ]] || warn "$entry"
    done <<<"$linked"
  else
    info "Kept $dir ($contents)."
  fi
}

# Succeeds once systemd reports the service stopped. When systemd cannot be asked, only a
# service with no unit file counts as stopped.
stop_systemd_service() {
  local unit_file="$1"
  local active_state

  systemctl --user disable --now "$SERVICE_NAME" </dev/null >/dev/null 2>&1 || true
  for _ in {1..30}; do
    active_state="$(systemctl --user show -p ActiveState --value "$SERVICE_NAME" </dev/null 2>/dev/null || true)"
    case "$active_state" in
      inactive|failed) return 0 ;;
      "")
        [[ ! -e "$unit_file" ]]
        return
        ;;
    esac
    sleep 1
  done
  return 1
}

uninstall_systemd_service() {
  local unit_file="$HOME/.config/systemd/user/$SERVICE_NAME"
  local proxy_file

  if command -v systemctl >/dev/null 2>&1 && ! stop_systemd_service "$unit_file"; then
    die "Could not confirm that $SERVICE_NAME stopped, so nothing was removed. Run this from your normal login session, where this works: systemctl --user stop $SERVICE_NAME. Then uninstall again."
  fi
  rm -f "$unit_file"
  proxy_file="$(service_proxy_file)"
  if [[ -n "$proxy_file" ]]; then
    rm -f "$proxy_file"
  fi
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload </dev/null >/dev/null 2>&1 || true
  fi
  info "Stopped and removed $SERVICE_NAME."
}

uninstall_launch_agent() {
  local plist="$HOME/Library/LaunchAgents/$LAUNCH_LABEL.plist"

  if command -v launchctl >/dev/null 2>&1 && ! stop_launch_agent; then
    die "The $LAUNCH_LABEL LaunchAgent is still running, so nothing was removed. Stop it with: launchctl bootout gui/$(id -u)/$LAUNCH_LABEL, then uninstall again."
  fi
  rm -f "$plist"
  info "Stopped and removed the $LAUNCH_LABEL LaunchAgent."
}

# Prints owned, foreground or none for the Tailscale Serve root handler on HTTPS port 443.
tailscale_route_verdict() {
  local python_bin="$1"
  local config_file="$2"

  "$python_bin" - "$config_file" <<'PY'
import json
import subprocess
import sys

from voice_for_terminal.config import ConfigError, load_config
from voice_for_terminal.pair import format_local_target

try:
    config = load_config(sys.argv[1])
except ConfigError as exc:
    sys.exit(f"Cannot read the Receiver config {sys.argv[1]}: {exc}")
target = format_local_target(config.host, config.port)

try:
    status = subprocess.run(
        ["tailscale", "serve", "status", "--json"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, check=True,
    )
    serve = json.loads(status.stdout) or {}
except (OSError, subprocess.SubprocessError, ValueError) as exc:
    sys.exit(f"Cannot read tailscale serve status --json: {exc}")


def has_root_to_receiver(scope):
    for host_port, web in scope.get("Web", {}).items():
        if host_port.endswith(":443") and web.get("Handlers", {}).get("/", {}).get("Proxy") == target:
            return True
    return False


if has_root_to_receiver(serve):
    print("owned")
elif any(has_root_to_receiver(scope) for scope in serve.get("Foreground", {}).values()):
    print("foreground")
else:
    print("none")
PY
}

# Removes only a background Tailscale Serve root handler that still proxies to this Receiver.
remove_tailscale_serve_route() {
  local install_dir="$1"
  local config_file="$2"
  local python_bin="$install_dir/.venv/bin/python"
  local verdict

  if ! command -v tailscale >/dev/null 2>&1; then
    return 0
  fi
  if [[ ! -x "$python_bin" ]]; then
    warn "The Receiver's Python is already gone, so its Tailscale Serve route cannot be checked. If you set one up, see tailscale serve status."
    return 0
  fi
  if ! tailscale_is_ready; then
    info "Tailscale is not running or signed in, so its Serve routes were left alone. If you set one up, see tailscale serve status."
    return 0
  fi

  if ! verdict="$(tailscale_route_verdict "$python_bin" "$config_file")"; then
    warn "Could not check the Tailscale Serve route, so it was left alone. Inspect it with: tailscale serve status"
    return 0
  fi

  case "$verdict" in
    owned)
      if tailscale serve --https=443 --set-path=/ off </dev/null; then
        info "Removed the Tailscale Serve route to this Receiver (other paths and ports were kept)."
      else
        warn "Could not remove the Tailscale Serve route. Remove it with: tailscale serve --https=443 --set-path=/ off"
      fi
      ;;
    foreground)
      warn "The Tailscale Serve route to this Receiver runs in the foreground; stop the process that owns it. Nothing was changed."
      ;;
    *)
      info "No Tailscale Serve root route points at this Receiver, so Tailscale was left alone."
      ;;
  esac
}

run_uninstall() {
  local purge="$1"
  local os_name install_dir config_dir config_file

  os_name="$(uname -s)"
  case "$os_name" in
    Linux|Darwin) ;;
    *) die "/voice for terminal laptop receiver requires Linux or macOS (detected: $os_name)." ;;
  esac
  check_user
  if [[ "$os_name" == "Darwin" ]]; then
    use_tailscale_app_cli
  fi

  install_dir="$HOME/.local/share/voice-for-terminal"
  config_dir="$HOME/.config/voice-for-terminal"
  config_file="$config_dir/config.toml"

  if [[ -e "$install_dir" ]]; then
    if [[ "$os_name" == "Darwin" ]]; then
      require_macos_install_dir "$install_dir"
    elif [[ ! -f "$install_dir/laptop/pyproject.toml" && ! -d "$install_dir/.venv" && ! -d "$install_dir/.git" ]]; then
      die "$install_dir does not look like a /voice for terminal install, so nothing was removed. Move your own files out of it, or delete it yourself."
    fi
  fi

  if [[ "$os_name" == "Darwin" ]]; then
    uninstall_launch_agent
  else
    uninstall_systemd_service
  fi
  remove_tailscale_serve_route "$install_dir" "$config_file"
  remove_pair_command "$install_dir/.venv/bin/voice-for-terminal-pair"

  remove_or_keep_dir 1 "$install_dir" "the Receiver, its private Python and its virtualenv"
  rm -rf "$install_dir.download"
  remove_or_keep_dir "$purge" "$config_dir" "config, certificate and bearer token"
  if [[ "$os_name" == "Darwin" ]]; then
    remove_or_keep_dir "$purge" "$HOME/Library/Caches/voice-for-terminal" "the Receiver's own speech model cache"
    remove_or_keep_dir "$purge" "$HOME/Library/Logs/voice-for-terminal" "logs"
  else
    remove_or_keep_dir "$purge" "$HOME/.cache/voice-for-terminal" "downloaded benchmark data"
    if [[ "$purge" -eq 1 ]]; then
      remove_keybind_blocks
    else
      local keybind_file
      for keybind_file in "$HOME/.config/hypr/bindings.lua" "$HOME/.config/hypr/hyprland.conf"; do
        if has_keybind_block "$keybind_file"; then
          info "Kept the Start-Dictation keybind in $keybind_file."
        fi
      done
    fi
    info "The speech model stays in the Hugging Face cache (normally $HOME/.cache/huggingface), which other apps may share. Logs stay in the systemd journal."
  fi
  if [[ "$purge" -eq 0 ]]; then
    info "With the config kept, installing again needs no new Pairing. To remove everything that was kept, run: curl -fsSL $INSTALL_SCRIPT_URL | bash -s -- --uninstall --purge"
  fi

  if [[ "$os_name" == "Linux" ]] && command -v ufw >/dev/null 2>&1; then
    info "If the installer opened a ufw rule for the Wi-Fi port, remove it: sudo ufw status numbered, then sudo ufw delete <number> for the rule commented voice-for-terminal."
  fi
  if [[ "$os_name" == "Darwin" ]]; then
    info "macOS keeps the Accessibility and Firewall entries for the Receiver's Python; remove them in System Settings if you want them gone."
  fi
  info "Uninstalled."
}

main() {
  local uninstall=0
  local purge=0

  while [[ "$#" -gt 0 ]]; do
    case "$1" in
      -h|--help)
        usage
        exit 0
        ;;
      --uninstall)
        uninstall=1
        ;;
      --purge)
        purge=1
        ;;
      *)
        printf '[/voice for terminal] ERROR: Unknown option: %s\n\n' "$1" >&2
        usage >&2
        exit 2
        ;;
    esac
    shift
  done

  if [[ "$purge" -eq 1 && "$uninstall" -eq 0 ]]; then
    printf '[/voice for terminal] ERROR: --purge only works together with --uninstall.\n\n' >&2
    usage >&2
    exit 2
  fi

  work_from_home_folder
  if [[ "$uninstall" -eq 1 ]]; then
    run_uninstall "$purge"
  else
    run_install
  fi
}

main "$@"
