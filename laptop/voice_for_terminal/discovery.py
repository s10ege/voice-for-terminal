"""Announce the receiver on the local network so the phone finds it by name.

The receiver answers to `vft-<id>.local` over multicast DNS (DNS-SD service type
`_voice-term._tcp`). The phone resolves that name each time it connects, so a changed
IP address needs no re-pairing. The pure-Python `zeroconf` library does the announcing,
so no avahi or Bonjour install is needed. A dedicated name (not the machine's own
hostname) avoids clashing with avahi, systemd-resolved or macOS Bonjour.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import ipaddress
import logging
import socket
import sys
import threading
from typing import Any

import ifaddr
from zeroconf import IPVersion, ServiceInfo, Zeroconf

from voice_for_terminal.tls import TlsIdentity


logger = logging.getLogger(__name__)

SERVICE_TYPE = "_voice-term._tcp.local."
ADDRESS_POLL_SECONDS = 30.0
_CGNAT = ipaddress.ip_network("100.64.0.0/10")  # Tailscale and carrier-grade NAT
_VIRTUAL_PREFIXES = ("docker", "br-", "veth", "virbr", "tailscale", "tun", "tap", "wg", "zt", "utun")

_NOT_ANNOUNCED = "The announcement cannot be sent on the local network, so phones will not find the Receiver by name"
_MACOS_HINT = (
    " In System Settings > Privacy & Security > Local Network, switch on python3 or python3.12, "
    "then restart the Receiver."
)


def lan_addresses(adapters: Iterable[Any]) -> list[str]:
    """IPv4 addresses of real LAN interfaces: no loopback, link-local, VPN or container ones."""
    found: set[str] = set()
    for adapter in adapters:
        if adapter.nice_name.lower().startswith(_VIRTUAL_PREFIXES):
            continue
        for ip in adapter.ips:
            if not ip.is_IPv4:
                continue
            address = ipaddress.IPv4Address(ip.ip)
            if address.is_loopback or address.is_link_local or address in _CGNAT:
                continue
            found.add(str(address))
    return sorted(found)


def _send_empty_query(address: str) -> None:
    """Send an mDNS packet that asks nothing from the interface with this address."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address))
        sock.sendto(bytes(12), ("224.0.0.251", 5353))


def _refusal(addresses: Iterable[str]) -> OSError | None:
    """Why this computer refuses to send from every address, or None. Zeroconf does not raise that error."""
    refusal = None
    for address in addresses:
        try:
            _send_empty_query(address)
            return None
        except OSError as exc:
            refusal = exc
    return refusal


class LanAdvertiser:
    """Registers the receiver with mDNS and keeps the announced addresses current."""

    def __init__(
        self,
        identity: TlsIdentity,
        port: int,
        *,
        zeroconf_factory: Callable[[], Any] = lambda: Zeroconf(ip_version=IPVersion.V4Only),
        adapters: Callable[[], Iterable[Any]] = ifaddr.get_adapters,
        poll_seconds: float = ADDRESS_POLL_SECONDS,
    ) -> None:
        self._identity = identity
        self._port = port
        self._zeroconf_factory = zeroconf_factory
        self._adapters = adapters
        self._poll_seconds = poll_seconds
        self._zeroconf: Any = None
        self._info: ServiceInfo | None = None
        self._announced: list[str] = []
        self._announced_on: set[int | None] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _service_info(self, addresses: list[str]) -> ServiceInfo:
        label = self._identity.hostname.removesuffix(".local")
        return ServiceInfo(
            SERVICE_TYPE,
            f"{label}.{SERVICE_TYPE}",
            port=self._port,
            addresses=[socket.inet_aton(address) for address in addresses],
            server=f"{self._identity.hostname}.",
            properties={"v": "2", "fp": self._identity.fingerprint},
        )

    def sync(self) -> None:
        """Announce the current LAN addresses; re-announce when they or their adapters changed."""
        adapters = list(self._adapters())
        addresses = lan_addresses(adapters)
        # An adapter that was unplugged and came back has a new index, and the open sockets do not reach it.
        indexes = {adapter.index for adapter in adapters if lan_addresses([adapter])}
        if addresses == self._announced and indexes == self._announced_on:
            return
        self._withdraw()
        if addresses:
            zeroconf = self._zeroconf_factory()
            info = self._service_info(addresses)
            try:
                zeroconf.register_service(info)
            except Exception:
                zeroconf.close()
                raise
            self._zeroconf, self._info = zeroconf, info
            if refusal := _refusal(addresses):
                logger.error("%s: %s.%s", _NOT_ANNOUNCED, refusal, _MACOS_HINT if sys.platform == "darwin" else "")
            else:
                logger.info(
                    "Announced %s on the local network (%s, port %d)",
                    self._identity.hostname,
                    ", ".join(addresses),
                    self._port,
                )
        else:
            logger.warning("No local network address found; not announcing the receiver")
        self._announced, self._announced_on = addresses, indexes

    def _withdraw(self) -> None:
        """Say goodbye and close the sockets, which zeroconf binds to the interfaces of the moment."""
        zeroconf, info = self._zeroconf, self._info
        self._zeroconf, self._info, self._announced = None, None, []
        if zeroconf is None or info is None:
            return
        try:
            zeroconf.unregister_service(info)
        finally:
            zeroconf.close()

    def _run(self) -> None:
        while not self._stop.wait(self._poll_seconds):
            try:
                self.sync()
            except Exception:
                logger.exception("Updating the local network announcement failed")

    def start(self) -> None:
        """Announce now and keep following address changes. Failure is logged, not raised."""
        try:
            self.sync()
        except Exception:
            logger.exception(
                "Could not announce the receiver on the local network; "
                "phones will not find it by name"
            )
        self._thread = threading.Thread(target=self._run, name="lan-advertiser", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        try:
            self._withdraw()
        except Exception:
            logger.exception("Stopping the local network announcement failed")
