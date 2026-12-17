"""SSID security UCI: security modes, PSK, OWE, PMF and 802.11r."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from ....application.contracts import PlatformCapabilities
from ....contexts.wireless.domain import (
    MAC_AUTH_FORMATS,
    MAC_AUTH_RADIUS,
    SECURITY_WPA_ENTERPRISE,
    PpskKey,
    RadioBand,
    RadiusProxy,
    RadiusServer,
    WirelessNetwork,
    WirelessSecurity,
)
from ....shared.domain import SecretValue
from ....contexts.wireless.ppsk import PpskProfileKey
from .addresses import is_plain_ip
from .local_radius import (
    EMPTY_PASSWORD_OPTION,
    HOSTS_OPTION,
    LOOPBACK_HOST,
    MAC_FORMAT_OPTION,
    MAX_SERVERS,
    PORT_OPTION,
)
from .uci_syntax import _normal_mac, _set, _truthy, uci_quote


# Omada WPA-Personal codes (Observed, lab, Controller 6.3.0.111, SSID editor
# "WPA Mode"): pskVer 1 = WPA-PSK, 2 = WPA2-PSK, 3 = WPA/WPA2-PSK,
# 4 = WPA2-PSK/WPA3-SAE; pskCipher 1 = Auto (TKIP+AES), 3 = AES. The editor
# offers no TKIP-only choice, so code 2 is refused rather than guessed.
# SSID item ``securityMode`` (Observed: 3 = WPA-Personal in lab SETs; 0 =
# None, 2 = WPA-Enterprise, 4 = PPSK without RADIUS and 5 = PPSK with RADIUS
# are Inferred from the controller's Security list). OWE (Security None with
# OWE ticked) arrives as securityMode 9 with ``oweSsidName`` on 2.4 and 5 GHz
# (Observed: lab, Controller 6.3.0.112, only after the AP reports
# devCap.supportOwe). The controller's SSID config also has ``oweEnable``,
# which it may send with securityMode 0 on 6 GHz (Inferred). Only None, OWE
# (when the OWE capability is on) and WPA-Personal are applied: anything else
# would otherwise come up as an open network, since OpenWrt gets no key for it.
SECURITY_NONE = 0


SECURITY_WPA_PERSONAL = 3


SECURITY_PPSK = (4, 5)
SECURITY_PPSK_WITHOUT_RADIUS = 4
# The agent reports devCap ppskNum 128, as EAP templates do (Observed:
# controller 6.3.0.112 model templates).
PPSK_MAX_KEYS = 128


SECURITY_OWE = 9


def _wlan_psk_key(wlan: WirelessNetwork) -> SecretValue | None:
    """The Wi-Fi key to write, or None for an open SSID.

    The security mode decides: a None SSID stays open even if the controller
    still sends an old key. Without a mode (older controllers) the key does.
    """
    security = wlan.security
    if security.security_mode not in (None, SECURITY_WPA_PERSONAL):
        return None
    key = security.psk_key
    return key if key is not None and key.reveal() else None


def _security_mode_errors(
    wlan: WirelessNetwork, capabilities: PlatformCapabilities, controller_host: str = ""
) -> list[str]:
    security = wlan.security
    mode = security.security_mode
    if _owe_requested(wlan):
        return _owe_errors(wlan, capabilities)
    if mode == SECURITY_NONE:
        return []
    if mode == SECURITY_WPA_PERSONAL:
        if _wlan_psk_key(wlan) is None:
            return [f"SSID {wlan.name!r}: WPA-Personal without a Wi-Fi key; not creating it as an open network"]
        return []
    if mode is None:
        return []
    if mode == SECURITY_WPA_ENTERPRISE:
        return [f"SSID {wlan.name!r}: {error}" for error in _enterprise_errors(wlan, capabilities, controller_host)]
    if mode == SECURITY_PPSK_WITHOUT_RADIUS and capabilities.supports_ppsk:
        return [f"SSID {wlan.name!r}: {error}" for error in _ppsk_errors(wlan, capabilities)]
    if mode == SECURITY_PPSK_WITHOUT_RADIUS:
        return [f"SSID {wlan.name!r}: PPSK is not supported"]
    if mode in SECURITY_PPSK:
        return [f"SSID {wlan.name!r}: PPSK with RADIUS is not supported"]
    return [f"SSID {wlan.name!r}: unsupported security mode code {mode}"]


# An SSID name is at most 32 bytes. In transition mode OpenWrt names the
# hidden OWE SSID "<name>OWE", so the name may use only 29 of them. The
# controller's ``oweSsidName`` ("_owe2_<name>", Observed) is not used: OpenWrt
# picks the name itself, and clients find the OWE SSID through the open one.
OWE_SUFFIX = "OWE"


SSID_MAX_BYTES = 32


def _owe_requested(wlan: WirelessNetwork) -> bool:
    mode = wlan.security.security_mode
    return mode == SECURITY_OWE or (mode == SECURITY_NONE and _truthy(wlan.security.raw.get("oweEnable")))


def _owe_transition(wlan: WirelessNetwork, capabilities: PlatformCapabilities) -> bool:
    """OWE with an open twin. 6 GHz allows no open SSID, so it gets OWE only (Inferred)."""
    return _owe_requested(wlan) and capabilities.supports_owe and wlan.band is not RadioBand.SIX_G


def _owe_errors(wlan: WirelessNetwork, capabilities: PlatformCapabilities) -> list[str]:
    if not capabilities.supports_owe:
        return [f"SSID {wlan.name!r}: OWE (Enhanced Open) is not supported (OWE capability is off)"]
    if not _owe_transition(wlan, capabilities):
        return []
    errors = []
    if len(wlan.name.encode()) + len(OWE_SUFFIX) > SSID_MAX_BYTES:
        errors.append(
            f"SSID {wlan.name!r}: OWE needs a name of {SSID_MAX_BYTES - len(OWE_SUFFIX)} bytes or less"
            f" (the hidden OWE SSID is the name plus {OWE_SUFFIX!r})"
        )
    if wlan.broadcast is False:
        # OpenWrt always broadcasts the open twin of an OWE SSID.
        errors.append(f"SSID {wlan.name!r}: Hide SSID with OWE is not supported")
    return errors


PSK_ENCRYPTION = {1: "psk", 2: "psk2", 3: "psk-mixed", 4: "sae-mixed"}


PSK_CIPHER_SUFFIX = {1: "+tkip+ccmp", 3: "+ccmp"}


PSK_VERSION_WPA3 = 4


# pmfMode 1 = Mandatory, 2 = Capable, 3 = Disable (Observed, same editor) ->
# hostapd ieee80211w 2 / 1 / 0.
PMF_IEEE80211W = {1: "2", 2: "1", 3: "0"}


_HEX = re.compile(r"^[0-9a-fA-F]+$")
_MAC = re.compile(r"^[0-9a-fA-F]{2}([-:][0-9a-fA-F]{2}){5}$")


def _psk_errors(wlan: WirelessNetwork, capabilities: PlatformCapabilities) -> list[str]:
    security = wlan.security
    errors = []
    version = security.psk_version
    if version is not None and version not in PSK_ENCRYPTION:
        errors.append(f"unsupported WPA-Personal version code {version}")
    elif version == PSK_VERSION_WPA3 and not capabilities.supports_wpa3_psk:
        errors.append("WPA3-PSK WLAN requested but WPA3-PSK capability is disabled")
    elif version != PSK_VERSION_WPA3 and not capabilities.supports_wpa2_psk:
        errors.append("PSK WLAN requested but WPA2-PSK capability is disabled")
    key_error = _psk_key_error(security.psk_key.reveal() if security.psk_key is not None else "")
    if key_error:
        errors.append(f"SSID {wlan.name!r}: {key_error}")
    if security.psk_cipher is not None and security.psk_cipher not in PSK_CIPHER_SUFFIX:
        errors.append(f"unsupported WPA cipher code {security.psk_cipher}")
    if security.pmf_mode is not None and security.pmf_mode not in PMF_IEEE80211W:
        errors.append(f"unsupported PMF mode code {security.pmf_mode}")
    # WPA (v1) gets no 802.11r lines, so a leftover enable11r is not checked.
    if security.fast_roaming and version != 1:
        if not capabilities.supports_80211r:
            errors.append("802.11r requested but the 802.11r capability is disabled (hostapd without 11r)")
        domain = security.ft_mobility_domain or ""
        if len(domain) != 4 or not _HEX.fullmatch(domain):
            errors.append("802.11r needs a 4-digit hex mobility domain")
        key = security.ft_key.reveal() if security.ft_key is not None else ""
        if key and (len(key) not in (32, 64) or not _HEX.fullmatch(key)):
            errors.append("802.11r key from the controller is not 32 or 64 hex digits")
    return errors


def _ppsk_errors(wlan: WirelessNetwork, capabilities: PlatformCapabilities) -> list[str]:
    """Why a PPSK SSID cannot be applied. Never echoes a key."""
    security = wlan.security
    keys = security.ppsk_keys
    errors = []
    if not keys:
        errors.append("PPSK without any key; not creating it as an open network")
    if wlan.band is RadioBand.SIX_G:
        # OpenWrt uses SAE on 6 GHz and skips wpa_psk_file there (Observed:
        # OpenWrt 25.12 ap.uc), so the SSID would have no key.
        errors.append("PPSK is not supported on 6 GHz")
    version = security.psk_version
    if version is not None and version not in PSK_ENCRYPTION:
        errors.append(f"unsupported WPA-Personal version code {version}")
    elif version == PSK_VERSION_WPA3:
        # The agent does not report supportPpskWpa3, and per-key SAE
        # passwords are not built.
        errors.append("PPSK with WPA3 is not supported")
    elif not capabilities.supports_wpa2_psk:
        errors.append("PSK WLAN requested but WPA2-PSK capability is disabled")
    if security.psk_cipher is not None and security.psk_cipher not in PSK_CIPHER_SUFFIX:
        errors.append(f"unsupported WPA cipher code {security.psk_cipher}")
    if security.pmf_mode is not None and security.pmf_mode not in PMF_IEEE80211W:
        errors.append(f"unsupported PMF mode code {security.pmf_mode}")
    if security.fast_roaming and version != 1:
        # Unknown whether FT-PSK with per-key PSKs works in hostapd.
        errors.append("802.11r with PPSK is not supported")
    return [*errors, *ppsk_key_errors(keys, capabilities)]


def ppsk_key_errors(keys: Sequence[PpskKey | PpskProfileKey], capabilities: PlatformCapabilities) -> list[str]:
    """Why these keys cannot be used on any SSID. Never echoes a key."""
    errors = []
    if len(keys) > PPSK_MAX_KEYS:
        errors.append(f"PPSK has {len(keys)} keys; at most {PPSK_MAX_KEYS} are supported")
    for number, entry in enumerate(keys, start=1):
        key_error = _psk_key_error(entry.key.reveal()) if entry.key.reveal() else "the key is empty"
        if key_error:
            errors.append(f"PPSK key {number}: {key_error}")
        if entry.mac is not None and not _MAC.fullmatch(entry.mac):
            errors.append(f"PPSK key {number}: invalid MAC address")
        if entry.vlan is not None and not 1 <= entry.vlan <= 4094:
            errors.append(f"PPSK key {number}: VLAN {entry.vlan} is not 1-4094")
    if any(entry.vlan for entry in keys) and not capabilities.supports_dynamic_vlan:
        errors.append("PPSK keys with a VLAN need the dynamic VLAN capability")
    return errors


def _psk_key_error(key: str) -> str | None:
    """Why OpenWrt would reject this Wi-Fi key, or None. Never echoes the key.

    OpenWrt takes 8-63 bytes as a passphrase and 64 characters as a raw PSK;
    anything else fails the interface with INVALID_WPA_PSK (Observed: OpenWrt
    25.12 ``/usr/share/ucode/wifi/ap.uc`` and ``/lib/netifd/hostapd.sh``).
    hostapd reads a raw PSK as hex. Its config is one setting per line, so a
    line break or NUL would cut the key (Inferred); tabs and other bytes pass.
    """
    if not key:
        return None
    if any(char in "\n\r\0" for char in key):
        return "Wi-Fi key contains a line break or NUL character"
    size = len(key.encode("utf-8"))
    if size == 64:
        return None if _HEX.fullmatch(key) else "a 64-character Wi-Fi key must be hex digits"
    if not 8 <= size <= 63:
        return "Wi-Fi key must be 8 to 63 bytes, or 64 hex digits"
    return None


def _psk_encryption(security: WirelessSecurity) -> str:
    version = security.psk_version
    if version is None:
        return "psk2"  # older controllers send no version
    encryption = PSK_ENCRYPTION[version]
    if version == PSK_VERSION_WPA3:
        return encryption  # SAE is AES only; OpenWrt picks CCMP
    return encryption + PSK_CIPHER_SUFFIX.get(security.psk_cipher or 0, "")


def _pmf_lines(section: str, security: WirelessSecurity) -> tuple[str, ...]:
    # WPA (v1) has no RSN, so no PMF. WPA3 needs PMF: OpenWrt already enables
    # it for sae-mixed, and the controller hides "Disable" there.
    if security.psk_version == 1 or security.pmf_mode not in PMF_IEEE80211W:
        return ()
    value = PMF_IEEE80211W[security.pmf_mode]
    if security.psk_version == PSK_VERSION_WPA3 and value == "0":
        return ()
    return (_set("wireless", section, "ieee80211w", value),)


def _fast_transition_lines(section: str, security: WirelessSecurity) -> tuple[str, ...]:
    # FT needs RSN (WPA2 or later); the controller hides 802.11r for WPA-PSK.
    if not security.fast_roaming or security.psk_version == 1:
        return ()
    lines = [
        _set("wireless", section, "ieee80211r", "1"),
        _set("wireless", section, "mobility_domain", (security.ft_mobility_domain or "").lower()),
        _set("wireless", section, "ft_over_ds", "0"),
    ]
    if security.psk_version != PSK_VERSION_WPA3:
        # FT-PSK only: each AP derives the keys from the PSK, no key exchange.
        lines.append(_set("wireless", section, "ft_psk_generate_local", "1"))
        return tuple(lines)
    # FT-SAE cannot derive keys locally. OpenWrt (wifi/ap.uc, hostapd.sh) reads
    # r0kh/r1kh only when ft_psk_generate_local is 0; without them it derives a key from
    # the mobility domain and the PSK, which only other OpenWrt APs share.
    lines.append(_set("wireless", section, "ft_psk_generate_local", "0"))
    if security.ft_key is not None:
        # Every AP in the site gets the same key from the controller.
        key = security.ft_key.reveal().lower()
        lines.append(f"add_list wireless.{section}.r0kh='ff:ff:ff:ff:ff:ff,*,{uci_quote(key)}'")
        lines.append(
            f"add_list wireless.{section}.r1kh='00:00:00:00:00:00,00:00:00:00:00:00,{uci_quote(key)}'"
        )
    return tuple(lines)


# WPA-Enterprise codes (Observed, lab, Controller 6.3.0.112, SSID editor "WPA
# Mode"): wpaVer 1 = WPA, 2 = WPA2, 3 = WPA/WPA2, 4 = WPA3. wpaCipher 1 = Auto
# (TKIP+AES) and 3 = AES for WPA to WPA/WPA2. For WPA3, wpaCipher 3 =
# Transition Mode CCMP-128 (the editor notes that 6 GHz uses Only Mode), 6 =
# Only Mode CCMP-128, 4 = Only Mode GCMP-256 and 5 = 192-Bit Mode GCMP-256.
# They map to OpenWrt's encryption values (Observed: OpenWrt 25.12
# /usr/share/ucode/wifi/iface.uc): wpa3-mixed offers WPA2 and WPA3, wpa3 only
# WPA3, and wpa3-192 is Suite-B 192 with GCMP-256.
ENTERPRISE_VERSION_WPA = 1
ENTERPRISE_VERSION_WPA3 = 4
ENTERPRISE_WPA3_TRANSITION = 3
ENTERPRISE_WPA3_192 = 5
ENTERPRISE_ENCRYPTION = {
    (1, 1): "wpa+tkip+ccmp",
    (1, 3): "wpa+ccmp",
    (2, 1): "wpa2+tkip+ccmp",
    (2, 3): "wpa2+ccmp",
    (3, 1): "wpa-mixed+tkip+ccmp",
    (3, 3): "wpa-mixed+ccmp",
    (4, 3): "wpa3-mixed",
    (4, 6): "wpa3+ccmp",
    (4, 4): "wpa3+gcmp256",
    (4, 5): "wpa3-192",
}
# ``wpaKeyUpdate``: group key (GTK) rekey period in seconds, 0 = off. The
# editor allows 30-86400 (Observed).
GROUP_REKEY_RANGE = range(30, 86401)
# ``radiusAccounting.updateInterval``: the editor allows 60-86400 (Observed).
ACCT_INTERIM_RANGE = range(60, 86401)
# RADIUS CoA/Disconnect port. The controller sends no port; 3799 is the
# RFC 5176 port and OpenWrt's default (Inferred: what an EAP listens on).
# The agent listens for CoA on the standard port and passes each request to
# hostapd's per-SSID listeners on local ports from COA_LOCAL_PORT up
# (coa_relay.py). COA_CLIENT_OPTION keeps the RADIUS server allowed to send.
COA_PORT = 3799
COA_LOCAL_PORT = 3800
COA_LOCAL_CLIENT = "127.0.0.1"
COA_CLIENT_OPTION = "openomada_coa_client"
# ``wpaEntNasid.mode`` (Observed): 0 = "Default (TP-Link: MAC Address)",
# 1 = "Follow Device Name", 2 = "Custom" with ``nasid``.
NAS_ID_MAC = 0
NAS_ID_DEVICE_NAME = 1
NAS_ID_CUSTOM = 2
# RFC 2865 attributes carry at most 253 bytes.
RADIUS_TEXT_MAX_BYTES = 253
_HOSTNAME = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")


def _enterprise_key(security: WirelessSecurity) -> tuple[int, int]:
    """(wpaVer, wpaCipher), with defaults for controllers that leave them out."""
    version = security.wpa_version if security.wpa_version is not None else 2
    default_cipher = ENTERPRISE_WPA3_TRANSITION if version == ENTERPRISE_VERSION_WPA3 else 3
    cipher = security.wpa_cipher if security.wpa_cipher is not None else default_cipher
    return version, cipher


def _enterprise_encryption(wlan: WirelessNetwork) -> str:
    key = _enterprise_key(wlan.security)
    if key == (ENTERPRISE_VERSION_WPA3, ENTERPRISE_WPA3_TRANSITION) and wlan.band is RadioBand.SIX_G:
        return "wpa3+ccmp"  # 6 GHz allows no WPA2 (Observed: editor note)
    return ENTERPRISE_ENCRYPTION[key]


def _enterprise_errors(
    wlan: WirelessNetwork, capabilities: PlatformCapabilities, controller_host: str = ""
) -> list[str]:
    """Why OpenWrt cannot apply this WPA-Enterprise SSID. Never echoes a secret."""
    security = wlan.security
    if not capabilities.supports_wpa_enterprise:
        return ["WPA-Enterprise needs hostapd with EAP (the full wpad package); the capability is off"]
    if not capabilities.supports_radius:
        return ["WPA-Enterprise needs RADIUS, but the RADIUS capability is off"]
    errors = []
    key = _enterprise_key(security)
    if key not in ENTERPRISE_ENCRYPTION:
        errors.append(f"unsupported WPA-Enterprise mode (wpaVer {key[0]}, wpaCipher {key[1]})")
    elif key[1] == ENTERPRISE_WPA3_192 and not capabilities.supports_wpa3_enterprise_192:
        errors.append("WPA3-Enterprise 192-bit needs hostapd with Suite-B 192")
    if not security.radius_auth_servers:
        errors.append("WPA-Enterprise without a RADIUS authentication server")
    errors.extend(_radius_server_errors("authentication", security.radius_auth_servers))
    if security.radius_accounting is not None and not security.radius_acct_servers:
        errors.append("RADIUS accounting is on, but no accounting server could be read")
    errors.extend(_radius_server_errors("accounting", security.radius_acct_servers))
    if security.radius_mac_auth is not None:
        errors.append("RADIUS MAC authentication is not supported on a WPA-Enterprise SSID")
    if any(server.radsec for server in (*security.radius_auth_servers, *security.radius_acct_servers)):
        errors.append("RadSec (RADIUS over TLS) is not supported")
    errors.extend(
        _proxy_errors(
            security.radius_proxy,
            (*security.radius_auth_servers, *security.radius_acct_servers),
            controller_host,
            capabilities,
        )
    )
    if security.radius_proxy is not None and security.coa_requested:
        errors.append("RADIUS CoA together with RADIUS Proxy is not supported")
    interim = security.acct_interim_seconds
    if security.acct_interim_requested and interim is None:
        errors.append("accounting interim update is on, but no interval was sent")
    elif interim is not None and interim not in ACCT_INTERIM_RANGE:
        errors.append(f"accounting interim update period {interim} s is outside 60-86400")
    errors.extend(_coa_errors(security, capabilities))
    rekey = security.group_rekey_seconds
    if rekey and rekey not in GROUP_REKEY_RANGE:
        errors.append(f"group key update period {rekey} s is outside 30-86400")
    errors.extend(_nas_id_errors(security))
    if security.pmf_mode is not None and security.pmf_mode not in PMF_IEEE80211W:
        errors.append(f"unsupported PMF mode code {security.pmf_mode}")
    if security.fast_roaming and key[0] != ENTERPRISE_VERSION_WPA:
        if not capabilities.supports_80211r:
            errors.append("802.11r requested but the 802.11r capability is disabled (hostapd without 11r)")
        domain = security.ft_mobility_domain or ""
        if len(domain) != 4 or not _HEX.fullmatch(domain):
            errors.append("802.11r needs a 4-digit hex mobility domain")
        ft_key = security.ft_key.reveal() if security.ft_key is not None else ""
        if ft_key and (len(ft_key) not in (32, 64) or not _HEX.fullmatch(ft_key)):
            errors.append("802.11r key from the controller is not 32 or 64 hex digits")
    return errors


def _radius_server_errors(role: str, servers: tuple[RadiusServer, ...]) -> list[str]:
    errors = []
    for server in servers:
        if not _valid_radius_host(server.host):
            errors.append(f"RADIUS {role} server {server.host[:64]!r} is not an IP address or host name")
        if not 1 <= server.port <= 65535:
            errors.append(f"RADIUS {role} server {server.host[:64]!r} has no valid port")
        secret = server.secret.reveal()
        if not secret:
            errors.append(f"RADIUS {role} server {server.host[:64]!r} has no shared secret")
        elif any(char in "\n\r\0" for char in secret):
            errors.append(f"RADIUS {role} secret contains a line break or NUL character")
    # OpenWrt takes a list of servers but one port and one secret for all of
    # them (Observed: OpenWrt 25.12 /lib/netifd/hostapd.sh, wireless schema).
    if len({(server.port, server.secret.reveal()) for server in servers}) > 1:
        errors.append(f"RADIUS {role} servers with different ports or secrets are not supported on OpenWrt")
    return errors


# hostapd sends the client's MAC address as twelve lower-case hex digits,
# and the same text as the password (Inferred: hostapd ieee802_11_auth.c,
# RADIUS_ADDR_FORMAT). It has no setting for another format or an empty
# password, so only that combination is applied.
MAC_AUTH_HOSTAPD_FORMAT = 0


def mac_auth_errors(
    wlan: WirelessNetwork, capabilities: PlatformCapabilities, portal: bool, controller_host: str = ""
) -> list[str]:
    """Why RADIUS MAC authentication of an open or WPA-Personal SSID cannot be applied."""
    auth = wlan.security.radius_mac_auth
    if auth is None:
        return []
    mode = wlan.security.security_mode
    if mode not in (None, SECURITY_NONE, SECURITY_WPA_PERSONAL) or _owe_requested(wlan):
        if mode == SECURITY_WPA_ENTERPRISE:
            return []  # refused with the WPA-Enterprise checks
        return ["RADIUS MAC authentication is only supported on open and WPA-Personal SSIDs"]
    if not capabilities.supports_radius_mac_auth:
        return ["RADIUS MAC authentication needs hostapd with RADIUS (full wpad), or OMADA_CAP_RADIUS_MAC_AUTH is off"]
    errors = []
    if auth.auth_type not in (None, MAC_AUTH_RADIUS):
        errors.append("MAC authentication through LDAP is not supported")
    if auth.mac_format is not None and auth.mac_format not in MAC_AUTH_FORMATS:
        errors.append(f"unknown MAC Address Format code {auth.mac_format}")
    if portal:
        errors.append("MAC authentication together with a portal is not supported")
    errors.extend(_proxy_errors(auth.proxy, (*auth.servers, *auth.acct_servers), controller_host, capabilities))
    if not auth.servers:
        errors.append("RADIUS MAC authentication without a RADIUS server")
    if any(server.radsec for server in (*auth.servers, *auth.acct_servers)):
        errors.append("RadSec (RADIUS over TLS) is not supported")
    errors.extend(_radius_server_errors("authentication", auth.servers))
    errors.extend(_radius_server_errors("accounting", auth.acct_servers))
    interim = auth.acct_interim_seconds
    if interim is not None and interim not in ACCT_INTERIM_RANGE:
        errors.append(f"accounting interim update period {interim} s is outside 60-86400")
    nas_id = auth.nas_id or ""
    if any(char in "\n\r\0" for char in nas_id) or len(nas_id.encode()) > RADIUS_TEXT_MAX_BYTES:
        errors.append("MAC authentication NAS ID is too long or has a line break")
    return errors


def mac_login_differs(wlan: WirelessNetwork) -> bool:
    """Whether hostapd alone cannot send this SSID's MAC checks.

    It sends the MAC as ``aabbccddeeff``, and the same text as password.
    """
    auth = wlan.security.radius_mac_auth
    if auth is None or wlan.security.security_mode == SECURITY_WPA_ENTERPRISE:
        return False
    return auth.empty_password or auth.mac_format not in (None, MAC_AUTH_HOSTAPD_FORMAT)


def mac_auth_lines(
    section: str, wlan: WirelessNetwork, controller_host: str = "", local_port: int | None = None
) -> tuple[str, ...]:
    """RADIUS servers for MAC authentication; OpenWrt then writes macaddr_acl 2."""
    auth = wlan.security.radius_mac_auth
    if auth is None or not auth.servers:
        return ()
    lines = _auth_lines(section, auth.servers, auth.proxy, controller_host, local_port)
    if local_port is not None and mac_login_differs(wlan):
        lines.append(_set("wireless", section, MAC_FORMAT_OPTION, str(auth.mac_format or MAC_AUTH_HOSTAPD_FORMAT)))
        if auth.empty_password:
            lines.append(_set("wireless", section, EMPTY_PASSWORD_OPTION, "1"))
    if auth.acct_servers:
        lines += _radius_lines(section, "acct", auth.acct_servers, auth.proxy, controller_host)
        if auth.acct_interim_seconds:
            lines.append(_set("wireless", section, "acct_interval", str(auth.acct_interim_seconds)))
    if auth.nas_id:
        lines.append(_set("wireless", section, "nasid", auth.nas_id))
    return tuple(lines)


# RADIUS Proxy: the AP sends RADIUS to the controller's RADIUS Proxy Server,
# with the profile's secret, and names the profile and the real server in one
# TP-Link Vendor-Specific attribute (vendor 11863): 11 the profile's
# ``proxyId`` (text), 12 the server's address (text), 13 its port (integer).
# Without 11 or 12 the controller drops the request (Observed: lab,
# Controller 6.3.0.112, Access-Request and Accounting-Request sent by hand).
# OpenWrt joins the items of ``radius_*_req_attr`` with spaces on one hostapd
# line, so all three go into a single attribute (Observed: OpenWrt 25.12
# common.uc ``append``; the controller accepted the combined form).
TPLINK_VENDOR_ID = 11863
PROXY_VSA_ID = 11
PROXY_VSA_SERVER = 12
PROXY_VSA_PORT = 13
# A RADIUS attribute value holds at most 253 bytes: the vendor id (4), the
# port (6) and two headers (4) leave 239 for the id and the address.
PROXY_TEXT_MAX_BYTES = 239


def _proxy_sub(vendor_type: int, value: bytes) -> bytes:
    return bytes((vendor_type, len(value) + 2)) + value


def proxy_attribute(proxy: RadiusProxy, server: RadiusServer) -> str:
    """hostapd's ``radius_*_req_attr`` value (``26:x:<hex>``) for RADIUS Proxy."""
    value = (
        TPLINK_VENDOR_ID.to_bytes(4, "big")
        + _proxy_sub(PROXY_VSA_ID, proxy.proxy_id.encode())
        + _proxy_sub(PROXY_VSA_SERVER, server.host.encode())
        + _proxy_sub(PROXY_VSA_PORT, server.port.to_bytes(4, "big"))
    )
    return f"26:x:{value.hex()}"


def _radius_lines(
    section: str, role: str, servers: tuple[RadiusServer, ...], proxy: RadiusProxy | None, controller_host: str
) -> list[str]:
    """``<role>_server``, ``_port`` and ``_secret`` (``role`` is auth or acct)."""
    if proxy is None:
        lines = [f"add_list wireless.{section}.{role}_server='{uci_quote(server.host)}'" for server in servers]
        lines.append(_set("wireless", section, f"{role}_port", str(servers[0].port)))
    else:
        # The controller forwards to the server named in the attribute, so
        # hostapd's failover to a second server does not happen.
        lines = [
            f"add_list wireless.{section}.{role}_server='{uci_quote(controller_host)}'",
            _set("wireless", section, f"{role}_port", str(proxy.port)),
            f"add_list wireless.{section}.radius_{role}_req_attr='{proxy_attribute(proxy, servers[0])}'",
        ]
    lines.append(_set("wireless", section, f"{role}_secret", servers[0].secret.reveal()))
    return lines


def _auth_lines(
    section: str,
    servers: tuple[RadiusServer, ...],
    proxy: RadiusProxy | None,
    controller_host: str,
    local_port: int | None,
) -> list[str]:
    """The authentication servers, through the agent's own one with ``local_port``.

    The agent's server (local_radius.py) then passes requests on to these.
    """
    if local_port is None:
        return _radius_lines(section, "auth", servers, proxy, controller_host)
    if proxy is None:
        hosts, port = [server.host for server in servers[:MAX_SERVERS]], servers[0].port
    else:
        hosts, port = [controller_host], proxy.port
    lines = [
        f"add_list wireless.{section}.auth_server='{LOOPBACK_HOST}'",
        _set("wireless", section, "auth_port", str(local_port)),
        _set("wireless", section, HOSTS_OPTION, " ".join(hosts)),
        _set("wireless", section, PORT_OPTION, str(port)),
        _set("wireless", section, "auth_secret", servers[0].secret.reveal()),
    ]
    if proxy is not None:
        lines.append(f"add_list wireless.{section}.radius_auth_req_attr='{proxy_attribute(proxy, servers[0])}'")
    return lines


def _proxy_errors(
    proxy: RadiusProxy | None,
    servers: tuple[RadiusServer, ...],
    controller_host: str,
    capabilities: PlatformCapabilities,
) -> list[str]:
    if proxy is None:
        return []
    if not capabilities.supports_radius_proxy:
        return ["RADIUS Proxy is off on this AP (OMADA_CAP_RADIUS_PROXY)"]
    errors = []
    if not _is_ip(controller_host):
        errors.append("RADIUS Proxy needs the controller's IP address, which the agent does not know yet")
    if not 1 <= proxy.port <= 65535:
        errors.append("RADIUS Proxy has no valid port")
    proxy_id = proxy.proxy_id
    if not proxy_id or not proxy_id.isascii() or not proxy_id.isprintable():
        errors.append("RADIUS Proxy id from the controller is empty or not plain text")
    elif any(len(proxy_id.encode()) + len(server.host.encode()) > PROXY_TEXT_MAX_BYTES for server in servers):
        errors.append("RADIUS Proxy id and server address are too long for one RADIUS attribute")
    return errors



def coa_lines(section: str, client: str, secret: str, port: int) -> list[str]:
    """hostapd's CoA listener for one SSID section, reached through the relay."""
    return [
        _set("wireless", section, "dae_client", COA_LOCAL_CLIENT),
        _set("wireless", section, "dae_secret", secret),
        _set("wireless", section, "dae_port", str(port)),
        _set("wireless", section, COA_CLIENT_OPTION, client),
    ]


def coa_wanted(security: WirelessSecurity) -> bool:
    """Whether this SSID asks for a CoA listener (hostapd's dae_* options)."""
    return (
        security.security_mode == SECURITY_WPA_ENTERPRISE
        and security.coa_requested
        and security.coa_secret is not None
        and bool(security.radius_auth_servers)
    )


def _coa_errors(security: WirelessSecurity, capabilities: PlatformCapabilities) -> list[str]:
    if not security.coa_requested:
        return []
    if not capabilities.supports_radius_coa:
        return ["RADIUS CoA is off on this AP (OMADA_CAP_RADIUS_COA=false)"]
    secret = security.coa_secret.reveal() if security.coa_secret is not None else ""
    if not secret:
        return ["RADIUS CoA is on, but it has no password"]
    if any(char in "\n\r\0" for char in secret):
        return ["RADIUS CoA password contains a line break or NUL character"]
    # hostapd takes CoA only from one client, given as an IP address. The
    # controller names none, so the agent uses the first authentication
    # server (Inferred: an EAP accepts CoA from its RADIUS server).
    auth = security.radius_auth_servers
    if auth and not _is_ip(auth[0].host):
        return ["RADIUS CoA needs the first authentication server as an IP address, not a host name"]
    return []


def _is_ip(host: str) -> bool:
    return is_plain_ip(host)


def _valid_radius_host(host: str) -> bool:
    return _is_ip(host) or bool(_HOSTNAME.fullmatch(host))


def _nas_id_errors(security: WirelessSecurity) -> list[str]:
    mode = security.nas_id_mode
    if mode is None or mode in (NAS_ID_MAC, NAS_ID_DEVICE_NAME):
        return []
    if mode != NAS_ID_CUSTOM:
        return [f"unsupported NAS ID mode {mode}"]
    nas_id = security.nas_id or ""
    if not nas_id:
        return ["custom NAS ID is empty"]
    if any(ord(char) < 32 for char in nas_id) or len(nas_id.encode()) > RADIUS_TEXT_MAX_BYTES:
        return ["custom NAS ID has control characters or is longer than 253 bytes"]
    return []


def _nas_identifier(security: WirelessSecurity, device_mac: str, device_name: str) -> str:
    """The NAS-Identifier to send, or "" to leave OpenWrt's default.

    An EAP's default is its MAC address. The format it uses is Unknown; the
    agent sends it as the controller shows MACs, AA-BB-CC-DD-EE-FF (Inferred).
    "Follow Device Name" uses the name the agent reports (OMADA_DEVICE_NAME),
    not a name set later in the controller.
    """
    mode = security.nas_id_mode
    if mode == NAS_ID_CUSTOM:
        return security.nas_id or ""
    if mode == NAS_ID_DEVICE_NAME:
        name = "".join(char for char in device_name if ord(char) >= 32)
        return name.encode()[:RADIUS_TEXT_MAX_BYTES].decode(errors="ignore")
    if mode == NAS_ID_MAC and device_mac:
        return device_mac.replace(":", "-").upper()
    return ""


def _enterprise_lines(
    section: str,
    wlan: WirelessNetwork,
    device_mac: str = "",
    device_name: str = "",
    controller_host: str = "",
    coa_port: int | None = None,
    local_port: int | None = None,
) -> tuple[str, ...]:
    security = wlan.security
    encryption = _enterprise_encryption(wlan)
    auth = security.radius_auth_servers
    lines = [_set("wireless", section, "encryption", encryption)]
    lines += _auth_lines(section, auth, security.radius_proxy, controller_host, local_port)
    acct = security.radius_acct_servers
    if acct:
        lines += _radius_lines(section, "acct", acct, security.radius_proxy, controller_host)
        if security.acct_interim_seconds:
            lines.append(_set("wireless", section, "acct_interval", str(security.acct_interim_seconds)))
    if coa_port is not None and coa_wanted(security):
        lines += coa_lines(section, auth[0].host, security.coa_secret.reveal(), coa_port)
    nas_id = _nas_identifier(security, device_mac, device_name)
    if nas_id:
        lines.append(_set("wireless", section, "nasid", nas_id))
    if security.group_rekey_seconds:
        lines.append(_set("wireless", section, "wpa_group_rekey", str(security.group_rekey_seconds)))
    version, _ = _enterprise_key(security)
    if version != ENTERPRISE_VERSION_WPA and security.pmf_mode in PMF_IEEE80211W:
        value = PMF_IEEE80211W[security.pmf_mode]
        # WPA3 needs PMF, so "Disable" is never written for it (as for
        # WPA3-Personal). WPA3-only modes need it mandatory: OpenWrt forces
        # that, so only "Mandatory" is written for them.
        wpa3 = encryption.startswith("wpa3")
        wpa3_only = wpa3 and encryption != "wpa3-mixed"
        if not (wpa3 and value == "0") and not (wpa3_only and value != "2"):
            lines.append(_set("wireless", section, "ieee80211w", value))
    if security.fast_roaming and version != ENTERPRISE_VERSION_WPA:
        # FT-EAP: the APs exchange keys with the key holders below. Without a
        # controller key OpenWrt derives one from the mobility domain and the
        # RADIUS secret, which only other OpenWrt APs share (Observed: ap.uc).
        lines += [
            _set("wireless", section, "ieee80211r", "1"),
            _set("wireless", section, "mobility_domain", (security.ft_mobility_domain or "").lower()),
            _set("wireless", section, "ft_over_ds", "0"),
            _set("wireless", section, "ft_psk_generate_local", "0"),
        ]
        if security.ft_key is not None:
            ft_key = uci_quote(security.ft_key.reveal().lower())
            lines.append(f"add_list wireless.{section}.r0kh='ff:ff:ff:ff:ff:ff,*,{ft_key}'")
            lines.append(f"add_list wireless.{section}.r1kh='00:00:00:00:00:00,00:00:00:00:00:00,{ft_key}'")
    return tuple(lines)


# PPSK keys are OpenWrt ``wifi-station`` sections. OpenWrt writes each one
# into hostapd's ``wpa_psk_file`` as ``[vlanid=<vid> ]<mac> <key>``, with
# 00:00:00:00:00:00 for a key any client may use (Observed: OpenWrt 25.12
# ``/usr/share/ucode/wifi/ap.uc`` iface_wpa_stations and the wifi-station
# schema).
PPSK_STATION_PREFIX = "openomada_ppsk_"
PPSK_IFACE_OPTION = "openomada_iface"
# PPSK v3 (see ppsk_profiles.py): the profile of an SSID section, and which
# of its keys were written.
PPSK_PROFILE_OPTION = "openomada_ppsk_profile"
PPSK_ACTIVE_OPTION = "openomada_ppsk_active"
ANY_STATION_MAC = "00:00:00:00:00:00"


def ppsk_station_name(section: str, number: int) -> str:
    return f"{PPSK_STATION_PREFIX}{section.removeprefix('openomada_')}_{number}"


def _ppsk_lines(section: str, wlan: WirelessNetwork) -> tuple[str, ...]:
    """The SSID's WPA settings without a main key, and one station per key."""
    security = wlan.security
    lines = [
        _set("wireless", section, "encryption", _psk_encryption(security)),
        *_pmf_lines(section, security),
    ]
    if security.ppsk_profile_id is not None:
        # PPSK v3: the expiry check finds the profile and the keys written.
        lines.append(_set("wireless", section, PPSK_PROFILE_OPTION, str(security.ppsk_profile_id)))
        if security.ppsk_active_keys is not None:
            lines.append(_set("wireless", section, PPSK_ACTIVE_OPTION, security.ppsk_active_keys))
    lines.extend(ppsk_station_lines(section, security.ppsk_keys))
    return tuple(lines)


def ppsk_station_lines(section: str, keys: tuple[PpskKey, ...]) -> list[str]:
    """One wifi-station per PPSK key of the SSID section."""
    lines: list[str] = []
    for number, entry in enumerate(keys):
        station = ppsk_station_name(section, number)
        lines.extend(
            (
                f"set wireless.{station}=wifi-station",
                _set("wireless", station, "openomada_managed", "1"),
                _set("wireless", station, PPSK_IFACE_OPTION, section),
                f"add_list wireless.{station}.iface='{uci_quote(section)}'",
                _set("wireless", station, "key", entry.key.reveal()),
                f"add_list wireless.{station}.mac='"
                + uci_quote(_normal_mac(entry.mac) if entry.mac else ANY_STATION_MAC)
                + "'",
            )
        )
        if entry.vlan:
            lines.append(_set("wireless", station, "vid", str(entry.vlan)))
    return lines


def stale_ppsk_station_lines(wireless_state: Mapping[str, Mapping[str, str]], sections: set[str]) -> list[str]:
    """Delete the agent's PPSK stations of SSID sections being rebuilt or removed."""
    return [
        f"delete wireless.{name}"
        for name, options in sorted(wireless_state.items())
        if options.get(".type") == "wifi-station"
        and options.get("openomada_managed") == "1"
        and options.get(PPSK_IFACE_OPTION) in sections
    ]
