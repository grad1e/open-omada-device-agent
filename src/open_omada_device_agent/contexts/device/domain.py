"""Static device identity and profile contracts."""
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol
from ...shared.domain import MacAddress, SecretValue

@dataclass(frozen=True)
class DeviceIdentity:
    mac: MacAddress
    name: str
    model: str
    model_version: str
    hardware_version: str
    firmware_version: str

# SET key ``system`` (Observed: lab, Controller 6.3.0.112): the device list's
# Reboot sends {"action": 0}; a Reboot Schedule sends {"action": 2,
# "param": {"rebootDelay": 60000}} a minute before its time. Other actions
# are Unknown.
SYSTEM_ACTION_REBOOT = 0
SYSTEM_ACTION_DELAYED_REBOOT = 2


@dataclass(frozen=True)
class SystemCommand:
    """A ``system`` command: reboot now or after ``reboot_delay_ms``."""

    action: int | None
    reboot_delay_ms: int | None = None


@dataclass(frozen=True)
class NetworkCheckRequest:
    """One Tools -> Network Check run (SET keys ``ping``/``traceroute``/``dnslookup``/``arptable``)."""

    kind: str
    cmd_id: str
    dest: str | None = None
    count: int | None = None
    packet_size: int | None = None


@dataclass(frozen=True)
class PacketCaptureRequest:
    """Network Tools -> Packet Capture (SET key ``packageCapture``).

    Observed (lab EAP225, Controller 6.3.0.112): ``{"nid", "captureInfo":
    {"duration", "totalSize", "packageSize", "interface", "captureMode" |
    "channel"}, "operation": "start"}``. ``interface`` is "LAN Port" for a
    wired capture or the SSID name for a wireless one.
    """

    operation: str
    cmd_id: str = ""
    duration: int | None = None
    total_size: int | None = None
    packet_size: int | None = None
    interface: str = ""
    wired: bool = False
    # Wireless only: the radio, 0 = 2.4 GHz, 1 = 5 GHz (Observed: lab Jio).
    radio_id: int | None = None


@dataclass(frozen=True)
class TransferChannelRequest:
    """SET key ``transferChannel``: open the file transfer connection.

    Observed (lab EAP225): ``{"port": 29815, "token"}``, plus ``aesKey`` and
    ``iv`` for an EAP paired with an encrypted session.
    """

    port: int
    token: str
    encrypted: bool = False

    def __repr__(self) -> str:  # never log the token
        return f"TransferChannelRequest(port={self.port}, encrypted={self.encrypted})"


@dataclass(frozen=True)
class DeviceCommonConfig:
    """SET key ``common``: the name given to the device in the controller.

    An EAP sends this name as its LLDP system name (Observed: EAP650 and
    EAP225 on an SG2428P). ``country`` is the site's country code; the agent
    logs it but keeps its own Wi-Fi country.
    """

    name: str | None = None
    country: int | None = None


@dataclass(frozen=True)
class LldpConfig:
    """SET key ``lldp``: the controller resolves the per-AP/site setting to on or off."""

    enabled: bool = False


MIN_UTC_OFFSET_MINUTES = -12 * 60
MAX_UTC_OFFSET_MINUTES = 14 * 60
# ``timeSetting.timeZone`` is the site's standard UTC offset in minutes plus 720
# (Observed: 1050 for UTC+05:30 on Controller 6.3.0.111).
TIME_ZONE_BASE = 720


@dataclass(frozen=True)
class DaylightSaving:
    """``dst`` from the controller: the next daylight-saving period.

    ``start``/``end`` are Unix times in seconds, ``offset`` is in seconds.
    """

    enabled: bool = False
    start: int = 0
    end: int = 0
    offset: int = 0


@dataclass(frozen=True)
class TimeZoneSetting:
    """Site time zone (``timeSetting`` + ``dst``) sent at every connect.

    ``daylight_saving`` is None when the controller sent no ``dst``: the
    device keeps the daylight-saving rules it already has.
    """

    utc_offset_minutes: int
    daylight_saving: DaylightSaving | None = field(default_factory=DaylightSaving)


# SNMPv3 enums used by the controller UI (Config -> Services -> SNMP).
SNMP_SECURITY_LEVELS = {0: "noAuthNoPriv", 1: "authNoPriv", 2: "authPriv"}
SNMP_AUTH_MODES = {1: "MD5", 2: "SHA"}
SNMP_PRIVACY_MODES = {1: "DES", 2: "AES"}


@dataclass(frozen=True)
class SnmpConfig:
    """SET key ``snmp``: SNMP agent settings (read-only access, as on an EAP)."""

    location: str = ""
    contact: str = ""
    v1v2c_enabled: bool = False
    community: SecretValue | None = field(default=None, repr=False)
    v3_enabled: bool = False
    v3_username: str = ""
    v3_security_level: int = 1
    v3_auth_mode: int = 1
    v3_password: SecretValue | None = field(default=None, repr=False)
    v3_privacy_mode: int = 1
    v3_privacy_password: SecretValue | None = field(default=None, repr=False)

    @property
    def enabled(self) -> bool:
        return self.v1v2c_enabled or self.v3_enabled


@dataclass(frozen=True)
class HardwareResetConfig:
    """SET key ``gpiod``: Config -> General -> Disable Hardware Reset."""

    disable_reset_button: bool = False


@dataclass(frozen=True)
class LedConfig:
    enabled: bool | None = None
    locate: bool | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class WifiControlLedConfig:
    enabled: bool | None = None
    is_pressed: bool | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)

class DeviceProfile(Protocol):
    def identity(self) -> DeviceIdentity: ...
    def device_info(self) -> Mapping[str, Any]: ...
    def device_misc(self) -> Mapping[str, Any]: ...
    def components_v2(self) -> Mapping[str, str]: ...
    def channel_info(self) -> tuple[Mapping[str, Any], ...]: ...
    def radio_cap(self) -> tuple[Mapping[str, Any], ...]: ...
    def dev_cap(self) -> Mapping[str, Any]: ...
