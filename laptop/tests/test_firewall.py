"""Tests for firewall detection and port opening, with every system command stubbed."""

from __future__ import annotations

import io
import os
from pathlib import Path
import subprocess
import sys

import pytest

from voice_for_terminal import firewall


UFW_RULE_FOR_PORT = "8766/tcp                   ALLOW       192.168.0.0/16"


@pytest.fixture(autouse=True)
def ufw_conf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The ufw settings file these tests read instead of the computer's own; ufw is on in it."""
    path = tmp_path / "ufw.conf"
    path.write_text("# comment\n\nENABLED=yes\nLOGLEVEL=low\n", encoding="utf-8")
    monkeypatch.setattr(firewall, "UFW_CONF", str(path), raising=False)
    return path


def make_run(
    *,
    active: tuple[str, ...] = (),
    ufw_status: str | None = None,
) -> tuple[firewall.Run, list[list[str]]]:
    calls: list[list[str]] = []

    def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        if command[:2] == ["systemctl", "is-active"]:
            state = "active" if command[2] in active else "inactive"
            return subprocess.CompletedProcess(command, 0 if state == "active" else 3, state + "\n", "")
        if command[:4] == ["sudo", "-n", "ufw", "status"]:
            if ufw_status is None:
                return subprocess.CompletedProcess(command, 1, "", "sudo: a password is required")
            return subprocess.CompletedProcess(command, 0, ufw_status, "")
        raise AssertionError(f"unexpected command {command}")

    return run, calls


def test_no_plan_without_an_active_firewall() -> None:
    run, _calls = make_run(active=())
    assert firewall.detect(8766, run=run, platform="linux") is None


def test_no_plan_off_linux() -> None:
    run, calls = make_run(active=("ufw",))
    assert firewall.detect(8766, run=run, platform="darwin") is None
    assert calls == []


def test_active_ufw_gets_a_plan_for_local_ranges_only() -> None:
    run, _calls = make_run(active=("ufw",), ufw_status="Status: active\n")

    plan = firewall.detect(8766, run=run, platform="linux")

    assert plan is not None and plan.name == "ufw"
    assert "8766" in plan.reason and "blocks incoming" in plan.reason
    sources = [command[command.index("from") + 1] for command in plan.commands]
    assert sources == ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
    for command in plan.commands:
        assert command[:2] == ("ufw", "allow")
        assert command[command.index("port") + 1] == "8766"
        assert command[command.index("proto") + 1] == "tcp"
        assert command[command.index("to") + 1] == "any"
    assert "sudo ufw allow from 192.168.0.0/16 to any port 8766 proto tcp" in plan.manual


def test_ufw_that_already_allows_the_port_needs_no_change() -> None:
    run, _calls = make_run(active=("ufw",), ufw_status=f"Status: active\n\n{UFW_RULE_FOR_PORT}\n")
    assert firewall.detect(8766, run=run, platform="linux") is None


def test_ufw_status_for_another_port_does_not_count() -> None:
    run, _calls = make_run(active=("ufw",), ufw_status="8765/tcp ALLOW 192.168.0.0/16\n")
    assert firewall.detect(8766, run=run, platform="linux") is not None


def test_ufw_that_is_installed_but_off_needs_no_change(ufw_conf: Path) -> None:
    ufw_conf.write_text("ENABLED=no\nLOGLEVEL=low\n", encoding="utf-8")
    run, _calls = make_run(active=("ufw",))
    assert firewall.detect(8766, run=run, platform="linux") is None


def test_ufw_that_is_off_does_not_hide_firewalld(ufw_conf: Path) -> None:
    ufw_conf.write_text("ENABLED=no\n", encoding="utf-8")
    run, _calls = make_run(active=("ufw", "firewalld"))
    plan = firewall.detect(8766, run=run, platform="linux")
    assert plan is not None and plan.name == "firewalld"


@pytest.mark.parametrize("content", [None, "LOGLEVEL=low\n"])
def test_ufw_without_a_readable_on_or_off_setting_goes_by_its_service(ufw_conf: Path, content: str | None) -> None:
    ufw_conf.unlink()
    if content is not None:
        ufw_conf.write_text(content, encoding="utf-8")
    run, _calls = make_run(active=("ufw",))
    plan = firewall.detect(8766, run=run, platform="linux")
    assert plan is not None and plan.name == "ufw"


def test_ufw_whose_rules_cannot_be_read_only_may_block() -> None:
    run, _calls = make_run(active=("ufw",), ufw_status=None)

    plan = firewall.detect(8766, run=run, platform="linux")

    assert plan is not None
    assert "may block" in plan.reason
    assert "blocks incoming" not in plan.reason


def test_firewalld_only_gets_instructions() -> None:
    run, _calls = make_run(active=("firewalld",))

    plan = firewall.detect(8766, run=run, platform="linux")

    assert plan is not None and plan.name == "firewalld"
    assert plan.commands == ()
    assert 'source address="192.168.0.0/16" port port="8766"' in plan.manual
    assert "firewall-cmd --reload" in plan.manual


@pytest.fixture
def ufw_plan() -> firewall.FirewallPlan:
    run, _calls = make_run(active=("ufw",), ufw_status="Status: active\n")
    plan = firewall.detect(8766, run=run, platform="linux")
    assert plan is not None
    return plan


def test_open_port_runs_sudo_commands_after_the_user_agrees(ufw_plan: firewall.FirewallPlan) -> None:
    out = io.StringIO()
    questions: list[str] = []
    ran: list[list[str]] = []

    def ask(question: str) -> bool:
        questions.append(question)
        return True

    def run_root(command: list[str]) -> int:
        ran.append(command)
        return 0

    assert firewall.open_port(ufw_plan, out=out, ask=ask, run_root=run_root) is True

    assert len(questions) == 1
    assert ran == [list(command) for command in ufw_plan.commands]
    assert "local network only" in out.getvalue()
    assert out.getvalue().index("blocks incoming") < out.getvalue().index("local network only")


def test_open_port_changes_nothing_when_the_user_declines(ufw_plan: firewall.FirewallPlan) -> None:
    out = io.StringIO()
    ran: list[list[str]] = []

    result = firewall.open_port(
        ufw_plan, out=out, ask=lambda _q: False, run_root=lambda c: ran.append(c) or 0
    )

    assert result is False
    assert ran == []
    assert "sudo ufw allow from 10.0.0.0/8" in out.getvalue()


def test_open_port_prints_instructions_when_there_is_no_terminal(ufw_plan: firewall.FirewallPlan) -> None:
    out = io.StringIO()
    ran: list[list[str]] = []

    result = firewall.open_port(
        ufw_plan, out=out, ask=lambda _q: None, run_root=lambda c: ran.append(c) or 0
    )

    assert result is False
    assert ran == []
    assert "no terminal" in out.getvalue()
    assert "To open it yourself, run:" in out.getvalue()


def test_open_port_prints_instructions_when_sudo_fails(ufw_plan: firewall.FirewallPlan) -> None:
    out = io.StringIO()

    result = firewall.open_port(ufw_plan, out=out, ask=lambda _q: True, run_root=lambda _c: 1)

    assert result is False
    assert "failed" in out.getvalue()
    assert "To open it yourself, run:" in out.getvalue()


def test_open_port_never_asks_for_instruction_only_plans() -> None:
    plan = firewall.FirewallPlan("firewalld", "reason", (), "  sudo firewall-cmd --reload")

    def ask(_question: str) -> bool:
        raise AssertionError("must not ask")

    assert firewall.open_port(plan, out=io.StringIO(), ask=ask) is False


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no /dev/tty")
@pytest.mark.parametrize(("typed", "answer"), [("y\n", True), ("YES\n", True), ("\n", False), ("n\n", False)])
def test_question_is_asked_and_answered_on_a_real_terminal(typed: str, answer: bool) -> None:
    import pty
    import termios

    # The child makes the pseudo-terminal its controlling terminal, which is what /dev/tty opens.
    child = (
        "import fcntl, sys, termios\n"
        "fcntl.ioctl(int(sys.argv[1]), termios.TIOCSCTTY, 0)\n"
        "from voice_for_terminal.firewall import _ask_on_terminal\n"
        "print(_ask_on_terminal('Open the port?'), flush=True)\n"
    )
    master, slave = pty.openpty()
    with os.fdopen(master, "r+b", buffering=0) as terminal, os.fdopen(slave, "rb", buffering=0) as controlling:
        attrs = termios.tcgetattr(controlling)
        attrs[3] &= ~(termios.ECHO | termios.ECHONL)
        termios.tcsetattr(controlling, termios.TCSANOW, attrs)
        terminal.write(typed.encode())
        with subprocess.Popen(
            [sys.executable, "-c", child, str(controlling.fileno())],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            text=True,
            pass_fds=(controlling.fileno(),),
            start_new_session=True,
        ) as proc:
            assert proc.stdout is not None
            # Written before the answer is read, so the question is already there.
            assert proc.stdout.readline() == f"{answer}\n"
            assert terminal.read(100) == b"Open the port? [y/N] "


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no /dev/tty")
def test_question_without_a_terminal_has_no_answer() -> None:
    child = "from voice_for_terminal.firewall import _ask_on_terminal; print(_ask_on_terminal('Open the port?'))"
    result = subprocess.run(
        [sys.executable, "-c", child],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        start_new_session=True,
        timeout=30,
    )
    assert result.stdout == "None\n", result.stderr


def test_reason_is_written_out_before_the_question(ufw_plan: firewall.FirewallPlan) -> None:
    written = io.BytesIO()
    out = io.TextIOWrapper(io.BufferedWriter(written), encoding="utf-8")

    def ask(_question: str) -> bool:
        assert b"ufw firewall is active" in written.getvalue()
        return False

    firewall.open_port(ufw_plan, out=out, ask=ask)
