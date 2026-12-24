"""The `voice-qr` command that install.sh puts on the PATH, on macOS and Linux, in an isolated HOME."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

from test_install_script import InstallerHarness, _write_exec, needs_file_permissions
from test_install_script_macos import MacHarness, _linux, _mac, _run_with_terminal, _uninstall


QUESTION = "Add this folder to your PATH in"
MARK = "voice-qr command (managed by install.sh)"
FLAVORS = ["linux", "macos"]


def _harness(tmp_path: Path, flavor: str, *, shell: str = "bash", on_path: bool = False) -> InstallerHarness:
    """A computer whose user has `shell`, with a home folder that has a space in its path."""
    folder = tmp_path / "my computer"
    folder.mkdir()
    h = _mac(folder) if flavor == "macos" else _linux(folder)
    plain_env = h.env
    path = f"{h.bin_dir}:{_link(h).parent}" if on_path else str(h.bin_dir)
    h.env = lambda extra=None: {**plain_env(extra), "SHELL": f"/bin/{shell}", "PATH": path}  # type: ignore[method-assign]
    return h


def _link(h: InstallerHarness) -> Path:
    return h.home / ".local" / "bin" / "voice-qr"


def _pair_bin(h: InstallerHarness) -> Path:
    return h.home / ".local" / "share" / "voice-for-terminal" / ".venv" / "bin" / "voice-for-terminal-pair"


def _long_command(h: InstallerHarness) -> str:
    return str(_pair_bin(h)).replace(" ", "\\ ")


def _start_file(h: InstallerHarness) -> Path:
    return h.home / (".bash_profile" if isinstance(h, MacHarness) else ".bashrc")


def _summary(res: subprocess.CompletedProcess[str], name: str = "Pair again") -> str:
    (line,) = (line for line in res.stdout.splitlines() if line.startswith(name))
    return line.partition(":")[2].strip()


def _new_terminal(
    h: InstallerHarness, command: str, *, login: bool | None = None
) -> subprocess.CompletedProcess[str]:
    """Run `command` in a fresh Bash, with either startup mode."""
    if login is None:
        login = isinstance(h, MacHarness)
    return subprocess.run(
        [str(h.bin_dir / "bash"), "-lic" if login else "-ic", command],
        env={"HOME": str(h.home), "PATH": str(h.bin_dir)},
        text=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        timeout=30,
    )


@pytest.mark.parametrize("flavor", FLAVORS)
def test_install_puts_voice_qr_on_the_path_and_names_it(tmp_path: Path, flavor: str) -> None:
    h = _harness(tmp_path, flavor, on_path=True)

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert _summary(res) == "voice-qr"
    assert _summary(res, "Manual token") == "voice-qr --show-token"
    assert QUESTION not in res.stdout
    assert not _start_file(h).exists()
    shown = subprocess.run(["voice-qr", "--show-token"], env=h.env(), text=True, capture_output=True, timeout=30)
    assert shown.returncode == 0, shown.stderr
    assert "█" in shown.stdout and "Bearer token: " in shown.stdout
    assert "voice-for-terminal-pair --show-token" in h.calls()


@pytest.mark.parametrize("flavor", FLAVORS)
def test_upgrade_adds_voice_qr_to_an_install_without_it_and_keeps_the_pairing(tmp_path: Path, flavor: str) -> None:
    h = _harness(tmp_path, flavor, on_path=True)
    assert h.run().returncode == 0
    _link(h).unlink()
    config_dir = h.home / ".config" / "voice-for-terminal"
    paired = {path: path.read_bytes() for path in config_dir.rglob("*") if path.is_file()}

    for _ in range(2):
        res = h.run()
        assert res.returncode == 0, res.stderr
        assert _summary(res) == "voice-qr"
        assert _link(h).resolve() == _pair_bin(h).resolve()

    assert {path: path.read_bytes() for path in config_dir.rglob("*") if path.is_file()} == paired


@pytest.mark.parametrize("flavor", FLAVORS)
@pytest.mark.parametrize("login_file", [".bash_profile", ".bash_login", ".profile", None])
def test_after_a_yes_a_new_terminal_finds_voice_qr(tmp_path: Path, flavor: str, login_file: str | None) -> None:
    """Bash's startup contract requires both modes to work without one file sourcing the other."""
    h = _harness(tmp_path, flavor)
    bashrc = h.home / ".bashrc"
    bashrc.write_text("export MINE=1", encoding="utf-8")
    profile = h.home / (login_file or ".bash_profile")
    if login_file:
        profile.write_text("export MINE=1", encoding="utf-8")
    lower_files = {
        ".bash_profile": (h.home / ".bash_login", h.home / ".profile"),
        ".bash_login": (h.home / ".profile",),
    }.get(login_file, ())
    for file in lower_files:
        file.write_text("export OTHER=1\n", encoding="utf-8")

    res = _run_with_terminal(h, "\n\n")

    assert res.returncode == 0, res.stderr
    assert res.stdout.count(QUESTION) == 1
    assert f"{QUESTION} {bashrc} and {profile}? [Y/n]" in res.stdout
    assert _summary(res) == "voice-qr   (in a new terminal)"
    first, line = bashrc.read_text(encoding="utf-8").splitlines()
    assert first == "export MINE=1" and MARK in line
    for login in (True, False):
        shown = _new_terminal(h, 'voice-qr && echo "mine=${MINE:-0}"', login=login)
        expected = 0 if login and login_file is None else 1
        assert shown.returncode == 0, shown.stderr
        assert "█" in shown.stdout and f"mine={expected}" in shown.stdout, shown.stderr

    again = _run_with_terminal(h, "")
    assert again.returncode == 0, again.stderr
    assert QUESTION not in again.stdout
    assert _summary(again) == "voice-qr   (in a new terminal)"
    for file in (bashrc, profile):
        assert file.read_text(encoding="utf-8").count(MARK) == 1
    for file in lower_files:
        assert file.read_text(encoding="utf-8") == "export OTHER=1\n"
    if login_file in (".bash_login", ".profile"):
        assert not (h.home / ".bash_profile").exists()

    assert _uninstall(h).returncode == 0
    assert bashrc.read_text(encoding="utf-8") == "export MINE=1\n"
    assert profile.read_text(encoding="utf-8") == ("export MINE=1\n" if login_file else "")
    for login in (True, False):
        assert _new_terminal(h, "command -v voice-qr", login=login).returncode != 0


@pytest.mark.parametrize("flavor", FLAVORS)
@pytest.mark.parametrize("terminal", [True, False])
def test_without_a_yes_the_printed_line_does_it(tmp_path: Path, flavor: str, terminal: bool) -> None:
    h = _harness(tmp_path, flavor)
    _start_file(h).write_text("export MINE=1", encoding="utf-8")

    res = _run_with_terminal(h, "\nn\n") if terminal else h.run()

    assert res.returncode == 0, res.stderr
    assert (QUESTION in res.stdout) is terminal
    assert _start_file(h).read_text(encoding="utf-8") == "export MINE=1"
    assert _summary(res) == _long_command(h)
    assert "█" in _new_terminal(h, _summary(res)).stdout

    lines = [line.partition("] ")[2] for line in res.stdout.splitlines() if MARK in line]
    assert len(lines) == 2
    for line in lines:
        assert _new_terminal(h, line).returncode == 0
    for login in (True, False):
        shown = _new_terminal(h, "voice-qr", login=login)
        assert shown.returncode == 0 and "█" in shown.stdout, shown.stderr
    assert _uninstall(h).returncode == 0
    for name in (".bashrc", ".bash_profile"):
        assert MARK not in (h.home / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("flavor", FLAVORS)
@pytest.mark.parametrize("missing_file", [".bashrc", ".bash_profile"])
@pytest.mark.parametrize("answer", ["y", "n", None])
def test_partial_bash_setup_only_adds_the_missing_line(
    tmp_path: Path, flavor: str, missing_file: str, answer: str | None
) -> None:
    h = _harness(tmp_path, flavor)
    assert _run_with_terminal(h, "\ny\n").returncode == 0
    missing = h.home / missing_file
    missing.unlink()
    existing = h.home / (".bash_profile" if missing_file == ".bashrc" else ".bashrc")
    before = existing.read_bytes()

    res = h.run() if answer is None else _run_with_terminal(h, f"{answer}\n")

    assert res.returncode == 0, res.stderr
    assert res.stdout.count(QUESTION) == (0 if answer is None else 1)
    if answer == "y":
        assert _summary(res) == "voice-qr   (in a new terminal)"
    else:
        assert _summary(res) == _long_command(h)
        (line,) = (line.partition("] ")[2] for line in res.stdout.splitlines() if MARK in line)
        assert _new_terminal(h, line).returncode == 0
    assert existing.read_bytes() == before
    assert missing.read_text(encoding="utf-8").count(MARK) == 1
    for login in (True, False):
        shown = _new_terminal(h, "voice-qr", login=login)
        assert shown.returncode == 0 and "█" in shown.stdout, shown.stderr


@pytest.mark.parametrize("flavor", FLAVORS)
@pytest.mark.parametrize("shell", ["zsh", "fish"])
def test_other_shells_find_voice_qr_in_a_new_terminal(tmp_path: Path, flavor: str, shell: str) -> None:
    h = _harness(tmp_path, flavor, shell=shell)
    start_file = h.home / {"zsh": ".zshrc", "fish": ".config/fish/config.fish"}[shell]

    res = _run_with_terminal(h, "\ny\n")

    assert res.returncode == 0, res.stderr
    assert start_file.read_text(encoding="utf-8").count(MARK) == 1
    assert not _start_file(h).exists()
    program = shutil.which(shell)
    if program:
        shown = subprocess.run(
            [program, "-ic", "voice-qr"], env={"HOME": str(h.home), "PATH": str(h.bin_dir)},
            text=True, capture_output=True, stdin=subprocess.DEVNULL, start_new_session=True, timeout=30,
        )
        assert "█" in shown.stdout, shown.stderr
    assert _uninstall(h).returncode == 0
    assert start_file.read_text(encoding="utf-8") == ""


@needs_file_permissions
def test_a_read_only_start_file_does_not_stop_the_install(tmp_path: Path) -> None:
    h = _harness(tmp_path, "linux")
    _start_file(h).write_text("export MINE=1\n", encoding="utf-8")
    _start_file(h).chmod(0o444)

    res = _run_with_terminal(h, "\n")

    assert res.returncode == 0, res.stderr
    assert QUESTION not in res.stdout
    assert MARK in res.stdout
    assert _summary(res) == _long_command(h)


@pytest.mark.parametrize("flavor", FLAVORS)
@pytest.mark.parametrize("failed_file", [".bashrc", ".bash_profile"])
def test_a_failed_bash_start_file_write_reports_only_the_missing_line(
    tmp_path: Path, flavor: str, failed_file: str
) -> None:
    h = _harness(tmp_path, flavor)
    failed = h.home / failed_file
    failed.symlink_to(h.home / "missing-folder" / "profile")

    res = _run_with_terminal(h, "\ny\n")

    assert res.returncode == 0, res.stderr
    assert _summary(res) == _long_command(h)
    (line,) = (line.partition("] ")[2] for line in res.stdout.splitlines() if MARK in line)
    failed.unlink()
    assert _new_terminal(h, line).returncode == 0
    for name in (".bashrc", ".bash_profile"):
        assert (h.home / name).read_text(encoding="utf-8").count(MARK) == 1
    for login in (True, False):
        shown = _new_terminal(h, "voice-qr", login=login)
        assert shown.returncode == 0 and "█" in shown.stdout, shown.stderr


@pytest.mark.parametrize("flavor", FLAVORS)
@pytest.mark.parametrize("place", ["same folder", "elsewhere on the PATH"])
def test_a_foreign_voice_qr_is_never_replaced_or_removed(tmp_path: Path, flavor: str, place: str) -> None:
    h = _harness(tmp_path, flavor, on_path=True)
    foreign = _link(h) if place == "same folder" else h.bin_dir / "voice-qr"
    foreign.parent.mkdir(parents=True, exist_ok=True)
    _write_exec(foreign, "#!/bin/sh\necho mine\n")

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert f"{foreign} is not from this installer" in res.stderr
    assert _summary(res) == _long_command(h)
    assert _summary(res, "Manual token") == f"{_long_command(h)} --show-token"
    assert foreign == _link(h) or not _link(h).exists()
    assert _uninstall(h, "--purge").returncode == 0
    assert foreign.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"


@needs_file_permissions
def test_a_command_folder_that_cannot_be_written_does_not_stop_the_install(tmp_path: Path) -> None:
    h = _harness(tmp_path, "linux", on_path=True)
    _link(h).parent.mkdir(parents=True)
    _link(h).parent.chmod(0o555)

    res = h.run()

    assert res.returncode == 0, res.stderr
    assert "Could not create" in res.stderr
    assert _summary(res) == _long_command(h)


@pytest.mark.parametrize("flavor", FLAVORS)
@pytest.mark.parametrize("flags", [(), ("--purge",)])
def test_uninstall_removes_voice_qr_and_only_its_own_line(tmp_path: Path, flavor: str, flags: tuple[str, ...]) -> None:
    h = _harness(tmp_path, flavor)
    original = "export MINE=1\n# the last line\n"
    real_file = h.home / "dotfiles"
    real_file.write_text(original, encoding="utf-8")
    _start_file(h).symlink_to(real_file)
    assert _run_with_terminal(h, "\ny\n").returncode == 0
    assert _link(h).is_symlink() and MARK in real_file.read_text(encoding="utf-8")
    neighbour = _write_exec(_link(h).parent / "other-command", "#!/bin/sh\n")

    res = _uninstall(h, *flags)

    assert res.returncode == 0, res.stderr
    assert not os.path.lexists(_link(h))
    assert neighbour.exists()
    assert _start_file(h).is_symlink()
    assert real_file.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("flavor", FLAVORS)
@pytest.mark.parametrize("locale", ["C.UTF-8", "en_US.UTF-8"])
@pytest.mark.parametrize(
    "original",
    [b"# T\xfcrk\xe7e\nexport MINE=1\n", b"export MINE=1\n# a\0b\nexport OTHER=1\n", b"export MINE=1\n# end\0"],
    ids=["latin-1", "nul", "nul at the end"],
)
def test_install_and_uninstall_keep_the_bytes_of_a_start_file(
    tmp_path: Path, flavor: str, locale: str, original: bytes
) -> None:
    h = _harness(tmp_path, flavor)
    plain_env = h.env
    h.env = lambda extra=None: {**plain_env(extra), "LC_ALL": locale}  # type: ignore[method-assign]
    _start_file(h).write_bytes(original)
    assert _run_with_terminal(h, "\ny\n").returncode == 0
    added = _start_file(h).read_bytes()
    assert added.startswith(original) and MARK.encode() in added

    res = _uninstall(h)

    assert res.returncode == 0, res.stderr
    assert _start_file(h).read_bytes() == original + (b"" if original.endswith(b"\n") else b"\n")


@pytest.mark.parametrize("flavor", FLAVORS)
@pytest.mark.parametrize(
    "mktemp",
    [
        pytest.param(
            'ln -s /dev/full "$HOME/full.$$" && echo "$HOME/full.$$"',
            marks=pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full"),
        ),
        "exit 1",
    ],
    ids=["full disk", "no temporary file"],
)
def test_uninstall_leaves_a_start_file_it_cannot_filter(tmp_path: Path, flavor: str, mktemp: str) -> None:
    h = _harness(tmp_path, flavor)
    files = [h.home / ".bashrc", h.home / ".bash_profile"]
    for file in files:
        file.write_text("export MINE=1\n", encoding="utf-8")
    assert _run_with_terminal(h, "\ny\n").returncode == 0
    before = [file.read_bytes() for file in files]
    h.remove_bin("mktemp")
    _write_exec(h.bin_dir / "mktemp", f"#!/bin/sh\n{mktemp}\n")

    res = _uninstall(h)

    assert res.returncode == 0, res.stderr
    assert [file.read_bytes() for file in files] == before
    for file in files:
        (warning,) = (line for line in res.stderr.splitlines() if "WARNING" in line and str(file) in line)
        assert MARK in warning
        assert f"Removed the voice-qr line from {file}" not in res.stdout


@pytest.mark.parametrize("flavor", FLAVORS)
def test_a_start_file_line_that_is_only_partly_written_is_taken_back(tmp_path: Path, flavor: str) -> None:
    """The write stops after a part of the line, as on a full disk.

    A file size limit does not do it: macOS does not apply it to what is appended to a file.
    """
    h = _harness(tmp_path, flavor)
    original = b"export MINE=1\n"
    _start_file(h).write_bytes(original)
    full_disk = tmp_path / "full disk.sh"
    full_disk.write_text(
        """printf() {
  if [[ "${2:-}" == *'(managed by install.sh)' ]]; then
    builtin printf '%s' "${2:0:20}"
    echo "partly written" >&2
    return 1
  fi
  builtin printf "$@"
}
""",
        encoding="utf-8",
    )
    plain_env = h.env
    h.env = lambda extra=None: {**plain_env(extra), "BASH_ENV": str(full_disk)}  # type: ignore[method-assign]

    res = _run_with_terminal(h, "\ny\n")

    assert res.returncode == 0, res.stderr
    assert "partly written" in res.stderr
    assert _start_file(h).read_bytes() == original
    assert _summary(res) == _long_command(h)
    assert MARK in res.stdout
