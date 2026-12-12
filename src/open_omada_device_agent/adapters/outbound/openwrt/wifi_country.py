"""Site country from the controller: set the Wi-Fi country on every radio.

When the site country changes, the controller sends SET key ``common`` with
``{"name": "<base64 name>", "country": <number>}`` to each AP (Inferred:
controller 6.3.0.112). The number is the ISO 3166-1 numeric code, except the
United States, which is 841 (the agent reports ``customizeRegion`` 841 too),
and South Korea, which may also come as 412. A full sync sends ``common``
without ``country``.

The agent sets ``wireless.<radio>.country`` and the kernel regulatory domain,
as OMADA_WIFI_COUNTRY does at startup, and saves the code in a state file.
At startup the saved code wins over OMADA_WIFI_COUNTRY, so the controller
stays in charge after a restart.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from .command_runner import ReconciliationResult

log = logging.getLogger("open_omada.wifi_country")

# ISO 3166-1 numeric code -> alpha-2, for the countries an Omada controller
# offers as a site country.
COUNTRY_BY_CODE: dict[int, str] = {
    8: "AL", 12: "DZ", 31: "AZ", 32: "AR", 36: "AU", 40: "AT", 44: "BS", 48: "BH",
    50: "BD", 51: "AM", 52: "BB", 56: "BE", 60: "BM", 68: "BO", 70: "BA", 76: "BR",
    84: "BZ", 96: "BN", 100: "BG", 112: "BY", 116: "KH", 124: "CA", 144: "LK",
    152: "CL", 156: "CN", 158: "TW", 170: "CO", 188: "CR", 191: "HR", 196: "CY",
    203: "CZ", 208: "DK", 214: "DO", 218: "EC", 222: "SV", 233: "EE", 234: "FO",
    246: "FI", 250: "FR", 268: "GE", 276: "DE", 300: "GR", 304: "GL", 308: "GD",
    316: "GU", 320: "GT", 332: "HT", 340: "HN", 344: "HK", 348: "HU", 352: "IS",
    356: "IN", 360: "ID", 364: "IR", 368: "IQ", 372: "IE", 376: "IL", 380: "IT",
    388: "JM", 392: "JP", 398: "KZ", 400: "JO", 404: "KE", 408: "KP", 410: "KR",
    412: "KR", 414: "KW", 422: "LB", 428: "LV", 434: "LY", 438: "LI", 440: "LT",
    442: "LU", 446: "MO", 458: "MY", 462: "MV", 470: "MT", 480: "MU", 484: "MX",
    492: "MC", 499: "ME", 504: "MA", 512: "OM", 524: "NP", 528: "NL", 554: "NZ",
    558: "NI", 578: "NO", 586: "PK", 591: "PA", 598: "PG", 600: "PY", 604: "PE",
    608: "PH", 616: "PL", 620: "PT", 630: "PR", 634: "QA", 642: "RO", 643: "RU",
    646: "RW", 682: "SA", 688: "RS", 702: "SG", 703: "SK", 704: "VN", 705: "SI",
    710: "ZA", 716: "ZW", 724: "ES", 752: "SE", 756: "CH", 760: "SY", 764: "TH",
    780: "TT", 784: "AE", 788: "TN", 792: "TR", 800: "UG", 804: "UA", 807: "MK",
    818: "EG", 826: "GB", 834: "TZ", 840: "US", 841: "US", 858: "UY", 860: "UZ",
    862: "VE", 887: "YE",
}


class CountryResult(Protocol):
    applied: bool
    changed: bool
    warnings: tuple[str, ...]


def country_code(number: int) -> str | None:
    """The two-letter Wi-Fi country for a controller country number."""
    return COUNTRY_BY_CODE.get(number)


def load_saved_country(path: Path) -> str:
    """The country last set by the controller, or "" if none was saved."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    code = data.get("country") if isinstance(data, dict) else None
    if isinstance(code, str) and len(code) == 2 and code.isalpha():
        return code.upper()
    return ""


class OpenWrtWifiCountryAdapter:
    """Command port for ``common.country``."""

    def __init__(self, apply: Callable[[str], CountryResult], state_file: Path) -> None:
        self._apply = apply
        self._state_file = state_file

    def reconcile(
        self, update: ApplyDeviceConfigurationCommand, capabilities: PlatformCapabilities
    ) -> ReconciliationResult:
        number = update.common.country if update.common is not None else None
        if number is None:
            return ReconciliationResult(applied=True, changed=False)
        if not capabilities.supports_wifi_country:
            log.info("Site country %s received; OMADA_CAP_WIFI_COUNTRY is off, not applied", number)
            return ReconciliationResult(applied=True, changed=False)
        code = country_code(number)
        if code is None:
            log.warning("Site country %s is not known; the Wi-Fi country is not changed", number)
            return ReconciliationResult(applied=True, changed=False)
        result = self._apply(code)
        for warning in result.warnings:
            log.warning(warning)
        self._save(code)
        if result.changed:
            log.info(
                "Wi-Fi country set to %s from the site country (%s); the channel lists the "
                "agent reports update when the agent restarts",
                code,
                number,
            )
        return ReconciliationResult(applied=True, changed=result.changed)

    def _save(self, code: str) -> None:
        if load_saved_country(self._state_file) == code:
            return
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            self._state_file.write_text(json.dumps({"country": code}) + "\n", encoding="utf-8")
        except OSError as error:
            log.warning("Could not save the site country to %s: %s", self._state_file, error)
