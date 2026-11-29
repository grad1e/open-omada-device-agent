"""SSID security UCI: security modes, PSK, OWE, PMF and 802.11r."""
from __future__ import annotations

import re

from ....application.contracts import PlatformCapabilities
from ....contexts.wireless.domain import RadioBand, WirelessNetwork, WirelessSecurity
from ....shared.domain import SecretValue
from .uci_syntax import _set, _truthy, uci_quote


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


SECURITY_WPA_ENTERPRISE = 2


SECURITY_WPA_PERSONAL = 3


SECURITY_PPSK = (4, 5)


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


def _security_mode_errors(wlan: WirelessNetwork, capabilities: PlatformCapabilities) -> list[str]:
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
        return [f"SSID {wlan.name!r}: WPA-Enterprise is not supported"]
    if mode in SECURITY_PPSK:
        return [f"SSID {wlan.name!r}: PPSK is not supported"]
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
