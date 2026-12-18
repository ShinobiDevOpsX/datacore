"""Shared adapter types and the connection-target allowlist (D-042).

Adapters are only used from workers (D-043). Every probe has a connect and an operation
timeout, uses the endpoint's own service identity, and never logs the password."""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass, field


class ProbeError(Exception):
    """`message` is safe to store and show: it never contains the password."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Target:
    engine: str
    host: str
    port: int
    tls_mode: str  # disable | require | verify-full
    timeout: float
    # Resolved, allowlisted address to dial. TLS still verifies the certificate against
    # `host` (14b, KI-029). Kafka/Redpanda with verify-full keep the name: their clients
    # resolve brokers themselves (advertised addresses are allowlist-checked, D-067).
    address: str
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    database: str | None = None
    admin_port: int | None = None
    # Kafka/Redpanda superusers an Admin listed (D-143); None when not set.
    superusers: tuple[str, ...] | None = None
    sasl_mechanism: str | None = None
    # The allowlist, for engines that learn further addresses after connecting (Kafka).
    allowed_networks: tuple[str, ...] = ()

    @property
    def tls(self) -> bool:
        return self.tls_mode != "disable"

    @property
    def verify(self) -> bool:
        return self.tls_mode == "verify-full"


@dataclass(frozen=True)
class ProbeResult:
    version: str | None
    detail: str


def allowed_address(host: str, port: int, networks: list[str]) -> str:
    """Resolves `host` and requires every address to fall inside an allowed network.
    Returns the first address. Refuses everything when no networks are configured."""
    if not networks:
        raise ProbeError(
            "No networks are allowed for database connections "
            "(set DATACORE_ENDPOINT_ALLOWED_NETWORKS)."
        )
    nets = [ipaddress.ip_network(n, strict=False) for n in networks]
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise ProbeError(f"Host {host} could not be resolved.") from None
    addresses = list(dict.fromkeys(str(info[4][0]) for info in infos))
    if not addresses:
        raise ProbeError(f"Host {host} could not be resolved.")
    for addr in addresses:
        ip = ipaddress.ip_address(addr.split("%")[0])
        if not any(ip in net for net in nets):
            raise ProbeError(f"{host} resolves to {ip}, which is outside the allowed networks.")
    return addresses[0]


def scrub(message: str, *secrets: str | None) -> str:
    """Removes secret values from driver error text and bounds its length."""
    for s in secrets:
        if s:
            message = message.replace(s, "***")
    message = " ".join(message.split())
    return message[:480]
