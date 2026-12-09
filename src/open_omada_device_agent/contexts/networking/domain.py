"""VLAN and DHCP intent, independent of UCI or a particular platform."""
from dataclasses import dataclass, field
from typing import Any, Mapping
from ...shared.domain import DomainError

class InvalidVlanId(DomainError):
    pass

@dataclass(frozen=True, order=True)
class VlanId:
    value: int
    def __post_init__(self) -> None:
        if not 1 <= int(self.value) <= 4094:
            raise InvalidVlanId(f"VLAN ID must be between 1 and 4094: {self.value}")

@dataclass(frozen=True)
class DhcpOption82:
    enabled: bool = False
    format: int | None = None
    delimiter: str | None = None
    circuit_id: tuple[int, ...] = ()
    remote_id: tuple[int, ...] = ()
    site_name: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class VlanAssignment:
    vlan_id: int | None = None
    vlan_pool_ids: tuple[str, ...] = ()
    dynamic_vlan_mode: int | None = None
    dhcp_option82: DhcpOption82 | None = None


def expand_vlan_pool(entries: tuple[str, ...]) -> frozenset[int]:
    """The VLAN IDs in an SSID's VLAN pool.

    The controller sends the IDs as typed, ranges included: a pool of
    ``20,21-22`` arrives as ``["20", "21-22"]`` (Observed: lab, 6.3.0.112).
    Raises InvalidVlanId for an entry that is not an ID or a range of IDs.
    """
    ids: set[int] = set()
    for entry in entries:
        text = str(entry).strip()
        first, dash, last = text.partition("-")
        try:
            start = int(first)
            end = int(last) if dash else start
        except ValueError:
            raise InvalidVlanId(f"VLAN pool entry is not a VLAN ID or range: {text!r}") from None
        if start > end:
            raise InvalidVlanId(f"VLAN pool range is reversed: {text!r}")
        VlanId(start)
        VlanId(end)
        ids.update(range(start, end + 1))
    return frozenset(ids)

@dataclass(frozen=True)
class ManagementVlan:
    enabled: bool
    vlan_id: int | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class LanIpSetting:
    """Device Config -> IP Settings (SET key ``lanSetting``).

    ``mode`` is ``"static"`` (connType 0) or ``"dhcp"`` (connType 1). The
    fallback address is what an EAP uses when DHCP gets no lease.
    """

    mode: str
    ip_address: str | None = None
    netmask: str | None = None
    gateway: str | None = None
    dns: tuple[str, ...] = ()
    fallback_enabled: bool = False
    fallback_ip: str | None = None
    fallback_netmask: str | None = None
    fallback_gateway: str | None = None



@dataclass(frozen=True)
class LanIpv6Setting:
    """Device Config -> IP Settings -> IPv6 (SET key ``lanv6Setting``).

    ``mode`` is ``"static"`` (connType 0) or ``"dynamic"`` (connType 1).
    ``dns`` is empty when the DNS servers come from the network (dnsMode 0).
    """

    enabled: bool
    mode: str = "dynamic"
    dns: tuple[str, ...] = ()
    address: str | None = None
    prefix_len: int | None = None
    gateway: str | None = None

def validate_vlan_id(vlan_id: int) -> int:
    return VlanId(int(vlan_id)).value
