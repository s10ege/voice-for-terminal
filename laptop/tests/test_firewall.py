"""Tests for firewall detection and port opening, with every system command stubbed."""

from __future__ import annotations

import io
import subprocess

import pytest

from voice_for_terminal import firewall


UFW_RULE_FOR_PORT = "8766/tcp                   ALLOW       192.168.0.0/16"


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
    run, _calls = make_run(active=("ufw",))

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


def test_firewalld_only_gets_instructions() -> None:
    run, _calls = make_run(active=("firewalld",))

    plan = firewall.detect(8766, run=run, platform="linux")

    assert plan is not None and plan.name == "firewalld"
    assert plan.commands == ()
    assert 'source address="192.168.0.0/16" port port="8766"' in plan.manual
    assert "firewall-cmd --reload" in plan.manual


@pytest.fixture
def ufw_plan() -> firewall.FirewallPlan:
    run, _calls = make_run(active=("ufw",))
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
