"""Detect a host firewall that would block phones from reaching the receiver.

Only Linux is handled here: ufw (the Omarchy default) can be opened for local network
ranges after the user agrees to sudo; firewalld gets printed instructions. Other
systems return no plan; on Windows, install.ps1 handles the firewall.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
import subprocess
import sys
from typing import TextIO

from voice_for_terminal.config import ConfigError, load_config


# Private address ranges used by home and office networks. Nothing outside them gets access.
LAN_RANGES = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")

Run = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class FirewallPlan:
    name: str
    reason: str
    commands: tuple[tuple[str, ...], ...]  # run as root; empty means instructions only
    manual: str


def _run_quiet(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def _service_active(name: str, run: Run) -> bool:
    try:
        return run(["systemctl", "is-active", name]).stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return False


def _ufw_already_allows(port: int, run: Run) -> bool:
    """Only answerable when sudo works without a prompt; otherwise assume it does not."""
    try:
        result = run(["sudo", "-n", "ufw", "status"])
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        return False
    return any(
        line.startswith(f"{port}/tcp") and "ALLOW" in line for line in result.stdout.splitlines()
    )


def detect(
    port: int,
    *,
    run: Run = _run_quiet,
    platform: str = sys.platform,
) -> FirewallPlan | None:
    """Return how to open `port` for the local network, or None when nothing blocks it."""
    if not platform.startswith("linux"):
        return None

    if _service_active("ufw", run):
        if _ufw_already_allows(port, run):
            return None
        commands = tuple(
            ("ufw", "allow", "from", cidr, "to", "any", "port", str(port), "proto", "tcp",
             "comment", "voice-for-terminal")
            for cidr in LAN_RANGES
        )
        return FirewallPlan(
            name="ufw",
            reason=(
                f"The ufw firewall is active and blocks incoming connections by default, so your "
                f"iPhone could not reach the receiver on TCP port {port}."
            ),
            commands=commands,
            manual="\n".join("  sudo " + " ".join(command) for command in commands),
        )

    if _service_active("firewalld", run):
        manual = "\n".join(
            [
                f"  sudo firewall-cmd --permanent --add-rich-rule="
                f"'rule family=\"ipv4\" source address=\"{cidr}\" port port=\"{port}\" "
                f"protocol=\"tcp\" accept'"
                for cidr in LAN_RANGES
            ]
            + ["  sudo firewall-cmd --reload"]
        )
        return FirewallPlan(
            name="firewalld",
            reason=(
                f"The firewalld firewall is active and may block your iPhone from reaching the "
                f"receiver on TCP port {port}."
            ),
            commands=(),
            manual=manual,
        )

    return None


def _ask_on_terminal(question: str) -> bool | None:
    """Ask yes/no on the controlling terminal; None when there is no terminal to ask on."""
    try:
        with open("/dev/tty", "r+", encoding="utf-8") as tty:
            tty.write(f"{question} [y/N] ")
            tty.flush()
            return tty.readline().strip().lower() in {"y", "yes"}
    except OSError:
        return None


def open_port(
    plan: FirewallPlan,
    *,
    out: TextIO,
    ask: Callable[[str], bool | None] = _ask_on_terminal,
    run_root: Callable[[list[str]], int] | None = None,
) -> bool:
    """Explain why, ask, and open the port with sudo. Print instructions when that is not done."""
    print(plan.reason, file=out)
    if plan.commands:
        print(
            "I can open that port for your local network only "
            f"({', '.join(LAN_RANGES)}). This needs sudo.",
            file=out,
        )
        answer = ask("Open the port now with sudo?")
        if answer:
            runner = run_root or _run_sudo
            if all(runner(list(command)) == 0 for command in plan.commands):
                print("Port opened for your local network.", file=out)
                return True
            print("Opening the port failed.", file=out)
        elif answer is None:
            print("There is no terminal to ask on, so nothing was changed.", file=out)
    print("To open it yourself, run:", file=out)
    print(plan.manual, file=out)
    return False


def _run_sudo(command: list[str]) -> int:
    return subprocess.run(["sudo", *command], stdin=subprocess.DEVNULL, check=False).returncode


def main(argv: list[str] | None = None, *, out: TextIO | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m voice_for_terminal.firewall",
        description="Open the receiver's local network port when a firewall blocks it.",
    )
    parser.add_argument("--config", help="Path to config.toml")
    args = parser.parse_args(argv)
    stream = out if out is not None else sys.stdout
    try:
        port = load_config(config_path=args.config).lan_port
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    plan = detect(port)
    if plan is None:
        return 0
    return 0 if open_port(plan, out=stream) else 1


if __name__ == "__main__":
    sys.exit(main())
