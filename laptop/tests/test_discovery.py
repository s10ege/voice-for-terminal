"""Tests for local network announcement, with zeroconf and the network interfaces stubbed."""

from __future__ import annotations

from dataclasses import dataclass
import errno
import logging
import socket
from pathlib import Path

import pytest

from voice_for_terminal import discovery, tls


_real_send_empty_query = discovery._send_empty_query


@pytest.fixture(autouse=True)
def _no_real_packets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(discovery, "_send_empty_query", lambda address: None)


@dataclass
class FakeIp:
    ip: object
    is_IPv4: bool = True


@dataclass
class FakeAdapter:
    nice_name: str
    ips: list[FakeIp]
    index: int = 2


class FakeZeroconf:
    def __init__(self) -> None:
        self.registered: list[discovery.ServiceInfo] = []
        self.events: list[str] = []
        self.closed = False

    def register_service(self, info: discovery.ServiceInfo) -> None:
        self.registered.append(info)
        self.events.append("register")

    def unregister_service(self, info: discovery.ServiceInfo) -> None:
        self.events.append("unregister")

    def close(self) -> None:
        self.closed = True


def wifi(*addresses: str, name: str = "wlan0") -> FakeAdapter:
    return FakeAdapter(name, [FakeIp(address) for address in addresses])


def test_lan_addresses_keeps_only_real_local_network_interfaces() -> None:
    adapters = [
        FakeAdapter("lo", [FakeIp("127.0.0.1")]),
        wifi("192.168.1.20", "169.254.3.4"),
        FakeAdapter("wlan0", [FakeIp(("fe80::1", 0, 3), is_IPv4=False)]),
        wifi("100.101.102.103", name="tailscale0"),
        wifi("100.64.0.9", name="eth9"),
        wifi("172.17.0.1", name="docker0"),
        wifi("10.1.2.3", name="eth0"),
    ]

    assert discovery.lan_addresses(adapters) == ["10.1.2.3", "192.168.1.20"]


@pytest.fixture
def identity(tmp_path: Path) -> tls.TlsIdentity:
    return tls.ensure_identity(tmp_path / "tls")


class FakeZeroconfFactory:
    """Hands out a new FakeZeroconf per call, like opening fresh sockets each time."""

    def __init__(self) -> None:
        self.instances: list[FakeZeroconf] = []

    def __call__(self) -> FakeZeroconf:
        self.instances.append(FakeZeroconf())
        return self.instances[-1]


def make_advertiser(
    identity: tls.TlsIdentity, interfaces: list[list[FakeAdapter]], factory: FakeZeroconfFactory
) -> discovery.LanAdvertiser:
    current = iter(interfaces)
    last: list[FakeAdapter] = interfaces[0]

    def adapters() -> list[FakeAdapter]:
        nonlocal last
        last = next(current, last)
        return last

    return discovery.LanAdvertiser(identity, 8766, zeroconf_factory=factory, adapters=adapters)


def test_announces_the_receiver_name_port_and_fingerprint(identity: tls.TlsIdentity) -> None:
    factory = FakeZeroconfFactory()
    advertiser = make_advertiser(identity, [[wifi("192.168.1.20")]], factory)

    advertiser.sync()

    (zc,) = factory.instances
    (info,) = zc.registered
    assert info.type == "_voice-term._tcp.local."
    assert info.name == f"{identity.hostname.removesuffix('.local')}._voice-term._tcp.local."
    assert info.server == f"{identity.hostname}."
    assert info.port == 8766
    assert info.addresses == [socket.inet_aton("192.168.1.20")]
    assert info.decoded_properties == {"v": "2", "fp": identity.fingerprint}


def test_unchanged_addresses_are_not_announced_again(identity: tls.TlsIdentity) -> None:
    factory = FakeZeroconfFactory()
    advertiser = make_advertiser(identity, [[wifi("192.168.1.20")]], factory)

    advertiser.sync()
    advertiser.sync()

    (zc,) = factory.instances
    assert zc.events == ["register"]
    assert not zc.closed


def test_the_same_address_on_a_replugged_adapter_is_announced_from_fresh_sockets(identity: tls.TlsIdentity) -> None:
    factory = FakeZeroconfFactory()
    before, after = wifi("192.168.1.20", name="eth0"), wifi("192.168.1.20", name="eth0")
    after.index = 3
    advertiser = make_advertiser(identity, [[before], [after], [after]], factory)

    for _ in range(3):
        advertiser.sync()

    old, new = factory.instances
    assert old.events == ["register", "unregister"] and old.closed
    assert new.events == ["register"] and not new.closed


def test_new_address_is_announced_from_fresh_sockets(identity: tls.TlsIdentity) -> None:
    factory = FakeZeroconfFactory()
    advertiser = make_advertiser(
        identity, [[wifi("192.168.1.20")], [wifi("192.168.7.55")]], factory
    )

    advertiser.sync()
    advertiser.sync()

    old, new = factory.instances
    assert old.events == ["register", "unregister"]
    assert old.closed
    assert new.events == ["register"]
    assert new.registered[0].addresses == [socket.inet_aton("192.168.7.55")]
    assert not new.closed


def test_going_offline_withdraws_the_announcement_until_an_address_returns(
    identity: tls.TlsIdentity,
) -> None:
    factory = FakeZeroconfFactory()
    advertiser = make_advertiser(
        identity, [[wifi("192.168.1.20")], [], [wifi("192.168.1.21")]], factory
    )

    advertiser.sync()
    advertiser.sync()
    assert len(factory.instances) == 1
    assert factory.instances[0].events == ["register", "unregister"]
    assert factory.instances[0].closed

    advertiser.sync()

    old, new = factory.instances
    assert new.events == ["register"]
    assert new.registered[0].addresses == [socket.inet_aton("192.168.1.21")]


def test_failed_announcement_is_retried_even_if_the_old_address_returns(
    identity: tls.TlsIdentity,
) -> None:
    class RefusingZeroconf(FakeZeroconf):
        def register_service(self, info: discovery.ServiceInfo) -> None:
            raise OSError("network is unreachable")

    instances: list[FakeZeroconf] = []

    def factory() -> FakeZeroconf:
        instances.append(RefusingZeroconf() if len(instances) == 1 else FakeZeroconf())
        return instances[-1]

    home, other = [wifi("192.168.1.20")], [wifi("192.168.7.55")]
    current = iter([home, other, home])
    advertiser = discovery.LanAdvertiser(
        identity, 8766, zeroconf_factory=factory, adapters=lambda: next(current)
    )

    advertiser.sync()
    with pytest.raises(OSError):
        advertiser.sync()
    advertiser.sync()

    assert instances[1].closed
    assert instances[2].events == ["register"]
    assert instances[2].registered[0].addresses == [socket.inet_aton("192.168.1.20")]


@pytest.mark.parametrize("refused", [True, False])
def test_the_log_says_when_the_announcement_cannot_be_sent(
    identity: tls.TlsIdentity, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, refused: bool
) -> None:
    def send(address: str) -> None:
        if refused or address == "10.1.2.3":
            raise OSError(errno.EHOSTUNREACH, "No route to host")

    monkeypatch.setattr(discovery, "_send_empty_query", send)
    monkeypatch.setattr(discovery.sys, "platform", "darwin")
    advertiser = make_advertiser(identity, [[wifi("10.1.2.3", "192.168.1.20")]], FakeZeroconfFactory())

    with caplog.at_level(logging.INFO):
        advertiser.sync()

    (record,) = caplog.records
    if refused:
        assert record.levelno == logging.ERROR
        assert "No route to host" in record.getMessage()
        assert "Privacy & Security > Local Network" in record.getMessage()
        assert "Announced" not in record.getMessage()
    else:
        assert record.getMessage().startswith(f"Announced {identity.hostname} ")


def test_the_empty_query_goes_to_the_multicast_group(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[object, ...]] = []

    class FakeSocket:
        def __init__(self, *args: object) -> None: ...
        def __enter__(self) -> FakeSocket:
            return self

        def __exit__(self, *args: object) -> None: ...
        def setsockopt(self, *args: object) -> None:
            sent.append(args)

        def sendto(self, *args: object) -> None:
            sent.append(args)

    monkeypatch.setattr(discovery.socket, "socket", FakeSocket)

    _real_send_empty_query("192.168.1.20")

    assert sent == [
        (socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton("192.168.1.20")),
        (bytes(12), ("224.0.0.251", 5353)),
    ]


def test_stop_withdraws_the_announcement_and_closes_zeroconf(identity: tls.TlsIdentity) -> None:
    factory = FakeZeroconfFactory()
    advertiser = make_advertiser(identity, [[wifi("192.168.1.20")]], factory)
    advertiser.start()

    advertiser.stop()

    (zc,) = factory.instances
    assert zc.events == ["register", "unregister"]
    assert zc.closed


def test_start_survives_a_network_failure(identity: tls.TlsIdentity) -> None:
    def broken_factory() -> FakeZeroconf:
        raise OSError("no multicast")

    advertiser = discovery.LanAdvertiser(
        identity,
        8766,
        zeroconf_factory=broken_factory,
        adapters=lambda: [wifi("192.168.1.20")],
    )

    advertiser.start()
    advertiser.stop()
