"""UCI text helpers: quoting, set lines and parsing `uci show wireless`."""
from __future__ import annotations

import re
from collections.abc import Mapping


WirelessState = Mapping[str, Mapping[str, str]]


def _normal_mac(mac: str) -> str:
    digits = re.sub(r"[^0-9a-fA-F]", "", mac).lower()
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


_UCI_SHOW_LINE = r"^{config}\.([^.=]+)(?:\.([^=]+))?=(.*)$"


def parse_uci_show(text: str, config: str = "wireless") -> dict[str, dict[str, str]]:
    """Parse ``uci show <config>`` into {section: {".type": ..., option: value}}."""
    sections: dict[str, dict[str, str]] = {}
    pattern = re.compile(_UCI_SHOW_LINE.format(config=re.escape(config)))
    for line in text.splitlines():
        match = pattern.match(line.strip())
        if match is None:
            continue
        name, option, value = match.groups()
        value = value.strip("'")
        section = sections.setdefault(name, {})
        if option is None:
            section[".type"] = value
        else:
            section[option] = value
    return sections


def _truthy(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "enable", "enabled"}
    return bool(value)


def _set(config: str, section: str, option: str, value: str) -> str:
    return f"set {config}.{section}.{option}='{uci_quote(value)}'"


def uci_quote(value: str) -> str:
    """Escape ``value`` for use inside single quotes in a ``uci batch`` line.

    libuci reads everything between single quotes literally (uci/file.c,
    parse_single_quote), so only the quote itself needs escaping: close the
    quote, add an escaped quote, reopen. A backslash stays as it is.
    """
    return value.replace("'", "'\\''")


def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", value).strip("_").lower()
